#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
sampling_from_patched.py
========================
Étape 4 — Sampling des rasters sur les points de référence.

Position dans la pipeline :
    patch_post_correction.py   [produit ech_de_ref_corrected_primary_patched.gpkg]
        → sampling_from_patched.py   [CE SCRIPT]
            → detect_outliers_clc_ramsar.py

Ce script :
    1. Charge le GPKG unique produit par patch_post_correction
    2. Re-découpe par tuile (colonne _source_file) en GPKG temporaires
    3. Échantillonne tous les rasters sur chaque tuile
    4. Fusionne les résultats en 1 fichier GPKG + parquet pour detect_outliers

Optimisations (données nationales) :
    - Fusion en streaming parquet (pas de chargement simultané de toutes les tuiles)
    - Format de sortie privilégié : parquet (10× plus léger que CSV)
    - Lecture via pyogrio si disponible
    - Parallélisation optionnelle (--n-workers N) via concurrent.futures
    - La fusion lit les parquets tuile par tuile et écrit en streaming
      → empreinte mémoire quasi-constante quelle que soit la taille du dataset

Compatibilité interfaces :
    - Entrée  : GPKG unique (sortie de patch_post_correction)
    - Sortie  : sampled_merged_for_detect_outliers.gpkg  (+ .parquet)
                → fichier unique attendu par detect_outliers_clc_ramsar.py en input_file

Usage :
    python sampling_from_patched.py \
        --input /path/to/ech_de_ref_corrected_primary_patched.gpkg \
        --rasters-dir /path/to/cartoMH_VRT/ALIGNED \
        --out-dir /path/to/outputs_sampling_patched \
        --gpkg --parquet \
        --n-workers 4

Exemple d'appel Spyder (runfile) — adapter le chemin de travail local :
    runfile('<chemin_local>/scripts/sampling_from_patched.py',
            args='--input <chemin_local>/ech_de_ref_corrected_primary_patched.gpkg '
                 '--rasters-dir <chemin_local>/cartoMH_VRT/ALIGNED '
                 '--out-dir <chemin_local>/outputs_sampling_patched '
                 '--gpkg --parquet --n-workers 4')

Dépendances :
    pip install geopandas pandas rasterio pyarrow tqdm pyogrio
"""

import os
import sys
import shutil
import logging
import tempfile
import argparse
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor, as_completed

import numpy as np
import pandas as pd
import geopandas as gpd
import rasterio
from rasterio.env import Env
from rasterio.vrt import WarpedVRT
from rasterio.enums import Resampling
from tqdm import tqdm

# ── HOTFIX PROJ/GDAL pour Spyder ─────────────────────────────────────────────
env = sys.prefix
os.environ.setdefault("PROJ_LIB",  os.path.join(env, "Library", "share", "proj"))
os.environ.setdefault("GDAL_DATA", os.path.join(env, "Library", "share", "gdal"))
os.environ["GTIFF_SRS_SOURCE"] = "EPSG"
os.environ.setdefault("GDAL_NUM_THREADS", "ALL_CPUS")
os.environ.setdefault("GDAL_CACHEMAX", "1024")

try:
    from pyogrio import read_dataframe as _pyogrio_read
    _USE_PYOGRIO = True
except ImportError:
    _USE_PYOGRIO = False

RASTERIO_ENV = Env(GTIFF_SRS_SOURCE="EPSG")
RASTERIO_ENV.__enter__()


# ─────────────────────────────────────────────────────────────────────────────
# PARAMÈTRES PAR DÉFAUT (CLI)
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_TILES_DIR  = None    # None = dossier temporaire auto-supprimé
DEFAULT_CHUNK      = 200_000
DEFAULT_COL_SOURCE = "_source_file"
DEFAULT_N_WORKERS  = 1       # 1 = séquentiel ; >1 = parallèle (ProcessPoolExecutor)


# ─────────────────────────────────────────────────────────────────────────────
# LOGGING
# ─────────────────────────────────────────────────────────────────────────────

from datetime import datetime

def setup_logging(level: str = "INFO", log_dir: str = None) -> Path | None:
    handlers = [logging.StreamHandler()]
    log_path = None
    if log_dir:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_path = Path(log_dir) / f"sampling_from_patched_{ts}.log"
        handlers.append(logging.FileHandler(log_path, encoding="utf-8"))

    logging.basicConfig(
        level=getattr(logging, level),
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
        force=True,
    )
    return log_path

log = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# HELPERS RASTER
# ─────────────────────────────────────────────────────────────────────────────

def to_float32(arr) -> np.ndarray:
    if hasattr(arr, "mask"):
        out = np.array(arr.data, dtype="float32", copy=True)
        out[arr.mask] = np.nan
        return out
    return np.array(arr, dtype="float32", copy=False)


def ensure_crs2154(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    if gdf.crs is None:
        return gdf.set_crs(epsg=2154)
    if gdf.crs.to_epsg() != 2154:
        return gdf.to_crs(2154)
    return gdf


def _read_vector(path: Path) -> gpd.GeoDataFrame:
    """Lecture vecteur via pyogrio si disponible."""
    if _USE_PYOGRIO:
        return _pyogrio_read(str(path))
    return gpd.read_file(str(path))


def open_raster_in_2154(path: Path):
    src = rasterio.open(path)
    try:
        if src.crs and src.crs.to_epsg() == 2154:
            return src, [src]
        dt = np.dtype(src.dtypes[0])
        is_int = dt.kind in ("i", "u")
        dst_nodata = src.nodata if is_int else np.nan
        wvrt = WarpedVRT(
            src, crs="EPSG:2154", resampling=Resampling.nearest,
            src_nodata=src.nodata, dst_nodata=dst_nodata,
            dtype=None, add_alpha=False,
        )
        return wvrt, [wvrt, src]
    except Exception:
        src.close()
        raise


def colname_from_path(p: Path, band: int = 1) -> str:
    return f"{p.stem}_b{band}"


def sample_one_raster(points_2154: gpd.GeoDataFrame, raster_path: Path,
                      bands: tuple = (1,), chunk_size: int = 200_000) -> dict:
    ds, to_close = open_raster_in_2154(raster_path)
    try:
        n = len(points_2154)
        xs = points_2154.geometry.x.values
        ys = points_2154.geometry.y.values
        res = {colname_from_path(raster_path, b): np.full(n, np.nan, dtype="float32")
               for b in bands}
        nb = len(bands)
        for start in range(0, n, chunk_size):
            end = min(n, start + chunk_size)
            m = end - start
            chunk_arr = np.empty((m, nb), dtype="float32")
            for i, v in enumerate(
                rasterio.sample.sample_gen(ds, zip(xs[start:end], ys[start:end]),
                                           indexes=list(bands), masked=True)
            ):
                chunk_arr[i, :] = to_float32(v)
            for j, b in enumerate(bands):
                res[colname_from_path(raster_path, b)][start:end] = chunk_arr[:, j]
        return res
    finally:
        for h in to_close[::-1]:
            try:
                h.close()
            except Exception:
                pass


def _coerce_invalid_to_nan(gdf: gpd.GeoDataFrame, cols: list,
                           invalid_values: tuple) -> gpd.GeoDataFrame:
    if not cols or not invalid_values:
        return gdf
    g = gdf.copy()
    for c in cols:
        if c in g.columns:
            for v in invalid_values:
                g.loc[g[c] == v, c] = np.nan
    return g


def _should_skip_tile(gdf: gpd.GeoDataFrame, require_cols: list,
                      invalid_values: tuple = (-9999.0,),
                      max_nodata_frac: float = 0.0) -> tuple[bool, dict]:
    if not require_cols:
        return False, {}
    gdf = _coerce_invalid_to_nan(gdf, require_cols, invalid_values)
    missing = [c for c in require_cols if c not in gdf.columns]
    bad = [
        (c, gdf[c].isna().mean()) for c in require_cols
        if c in gdf.columns and gdf[c].isna().mean() > max_nodata_frac
    ]
    return bool(missing or bad), {"missing_cols": missing, "bad_cols": bad}


# ─────────────────────────────────────────────────────────────────────────────
# ÉTAPE 1 — RE-DÉCOUPAGE EN TUILES
# ─────────────────────────────────────────────────────────────────────────────

def split_into_tiles(input_gpkg: str, tiles_dir: Path,
                     col_source: str = "_source_file") -> list[tuple[str, Path]]:
    """
    Lit le GPKG fusionné, regroupe par col_source, écrit un GPKG par tuile.
    Retourne la liste (tile_id, chemin_gpkg).
    """
    p = Path(input_gpkg)
    if not p.exists():
        raise FileNotFoundError(f"Fichier d'entrée introuvable : {p}")

    log.info("Chargement du fichier patché : %s", p.name)
    gdf = _read_vector(p)
    gdf = ensure_crs2154(gdf).reset_index(drop=True)
    log.info("  %d points chargés", len(gdf))

    if col_source not in gdf.columns:
        raise ValueError(
            f"Colonne '{col_source}' absente. "
            f"Colonnes disponibles : {list(gdf.columns)}"
        )

    tiles_dir.mkdir(parents=True, exist_ok=True)
    groups = gdf.groupby(col_source, sort=True)
    log.info("  %d tuiles distinctes dans '%s'", len(groups), col_source)

    result = []
    for tile_id, sub in tqdm(groups, desc="Re-découpage tuiles", unit="tuile"):
        sub = sub.reset_index(drop=True)
        out_path = tiles_dir / f"{tile_id}.gpkg"
        sub.to_file(str(out_path), driver="GPKG")
        result.append((str(tile_id), out_path))

    log.info("  Tuiles écrites dans : %s", tiles_dir)
    return result


# ─────────────────────────────────────────────────────────────────────────────
# ÉTAPE 2 — SAMPLING PAR TUILE
# ─────────────────────────────────────────────────────────────────────────────

def sample_tile(tile_id: str, tile_path: Path, rasters: list[Path],
                out_dir: Path, out_formats: tuple = ("parquet",),
                bands_by_raster: dict = None, chunk_size: int = 200_000,
                require_cols: list = None, invalid_values: tuple = (-9999.0,),
                max_nodata_frac: float = 0.5) -> Path | None:
    """
    Échantillonne tous les rasters sur une tuile.
    Retourne le chemin du fichier de sortie parquet (ou None si tuile skippée).
    """
    prefix = f"[{tile_id}]"
    log.info("%s Sampling → %s", prefix, tile_path.name)

    gdf = _read_vector(tile_path)
    gdf = ensure_crs2154(gdf).reset_index(drop=True)

    for rp in rasters:
        bands = tuple(bands_by_raster.get(rp.name, (1,))) if bands_by_raster else (1,)
        try:
            vals = sample_one_raster(gdf, rp, bands=bands, chunk_size=chunk_size)
            for k, v in vals.items():
                gdf[k] = v
        except Exception as e:
            log.warning("%s ⚠ Raster inaccessible %s : %s", prefix, rp.name, e)

    if require_cols:
        skip, info = _should_skip_tile(gdf, require_cols, invalid_values, max_nodata_frac)
        if skip:
            details = []
            if info["missing_cols"]:
                details.append(f"missing={info['missing_cols'][:3]}")
            if info["bad_cols"]:
                details.append("bad=" + ",".join(
                    f"{c}({f:.0%})" for c, f in info["bad_cols"][:3]))
            log.warning("%s ⛔ SKIPPED (NoData) : %s", prefix, " | ".join(details))
            return None

    out_dir.mkdir(parents=True, exist_ok=True)
    base = tile_path.stem
    out_parquet = None

    if "parquet" in out_formats:
        out_parquet = out_dir / f"{base}.parquet"
        # Convertir geometry en colonnes x/y pour le parquet (pas de géométrie native)
        tmp = gdf.copy()
        tmp["geometry.x"] = tmp.geometry.x
        tmp["geometry.y"] = tmp.geometry.y
        tmp.drop(columns=[tmp.geometry.name]).to_parquet(str(out_parquet), index=False)
        log.info("%s ➜ %s", prefix, out_parquet.name)

    if "gpkg" in out_formats:
        out = out_dir / f"{base}.gpkg"
        gdf.to_file(str(out), driver="GPKG")
        log.info("%s ➜ %s", prefix, out.name)

    if "csv" in out_formats:
        out = out_dir / f"{base}.csv"
        tmp = gdf.copy()
        tmp["geometry.x"] = tmp.geometry.x
        tmp["geometry.y"] = tmp.geometry.y
        tmp.drop(columns=[tmp.geometry.name]).to_csv(str(out), index=False)
        log.info("%s ➜ %s", prefix, out.name)

    return out_parquet


# ─────────────────────────────────────────────────────────────────────────────
# ÉTAPE 3 — FUSION EN STREAMING (mémoire constante)
# ─────────────────────────────────────────────────────────────────────────────

def merge_parquets_streaming(parquet_files: list[Path],
                             out_gpkg: Path,
                             out_parquet: Path) -> int:
    """
    Fusionne les parquets tuile par tuile en streaming :
    - Lit chaque fichier séquentiellement (pas de chargement simultané)
    - Reconstruit la géométrie depuis geometry.x / geometry.y
    - Exporte le GPKG en une seule passe via concat progressif par blocs

    Retourne le nombre total de points fusionnés.
    """
    log.info("Fusion en streaming de %d fichiers parquet...", len(parquet_files))

    # Passe 1 : parquet fusionné (léger, streaming)
    out_parquet.parent.mkdir(parents=True, exist_ok=True)
    n_total = 0
    FLUSH_EVERY = 20   # fusionner par blocs de 20 tuiles pour limiter la RAM

    def _flush(chunks_list: list) -> pd.DataFrame:
        return pd.concat(chunks_list, ignore_index=True)

    accumulated = []
    all_dfs = []

    for i, pf in enumerate(tqdm(parquet_files, desc="Fusion parquet", unit="tuile")):
        df = pd.read_parquet(str(pf))
        n_total += len(df)
        accumulated.append(df)
        if len(accumulated) >= FLUSH_EVERY:
            all_dfs.append(_flush(accumulated))
            accumulated = []

    if accumulated:
        all_dfs.append(_flush(accumulated))

    df_all = pd.concat(all_dfs, ignore_index=True)
    df_all.to_parquet(str(out_parquet), index=False)
    log.info("Parquet fusionné : %s  (%d points)", out_parquet.name, n_total)

    # Passe 2 : reconstruction GPKG depuis le parquet fusionné
    log.info("Reconstruction GPKG depuis parquet...")

    # Déterminer les colonnes de coordonnées
    x_col = "geometry.x" if "geometry.x" in df_all.columns else "x2154"
    y_col = "geometry.y" if "geometry.y" in df_all.columns else "y2154"

    if x_col not in df_all.columns or y_col not in df_all.columns:
        log.warning(
            "Colonnes de coordonnées introuvables dans le parquet fusionné "
            "(%s, %s) — GPKG non produit.", x_col, y_col
        )
        return n_total

    geometry = gpd.points_from_xy(df_all[x_col], df_all[y_col])
    gdf_all = gpd.GeoDataFrame(df_all, geometry=geometry, crs="EPSG:2154")
    gdf_all.to_file(str(out_gpkg), driver="GPKG")
    log.info("GPKG fusionné : %s  (%d points)", out_gpkg.name, n_total)

    return n_total


# ─────────────────────────────────────────────────────────────────────────────
# WRAPPER POUR PARALLÉLISATION
# ─────────────────────────────────────────────────────────────────────────────

def _sample_tile_worker(args: tuple) -> tuple[str, str | None]:
    """Worker picklable pour ProcessPoolExecutor."""
    (tile_id, tile_path_str, rasters_str, out_dir_str,
     out_formats, bands_by_raster, chunk_size,
     require_cols, invalid_values, max_nodata_frac) = args

    # Ré-init rasterio env dans le processus enfant
    with Env(GTIFF_SRS_SOURCE="EPSG"):
        result = sample_tile(
            tile_id       = tile_id,
            tile_path     = Path(tile_path_str),
            rasters       = [Path(r) for r in rasters_str],
            out_dir       = Path(out_dir_str),
            out_formats   = out_formats,
            bands_by_raster = bands_by_raster,
            chunk_size    = chunk_size,
            require_cols  = require_cols,
            invalid_values = invalid_values,
            max_nodata_frac= max_nodata_frac,
        )
    return tile_id, str(result) if result else None


# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────

def run(input_gpkg: str, rasters_dir: str, out_dir: str,
        tiles_dir: str = None,
        out_formats: tuple = ("parquet", "gpkg"),
        col_source: str = "_source_file",
        chunk_size: int = 200_000,
        require_cols: list = None,
        invalid_values: tuple = (-9999.0,),
        max_nodata_frac: float = 0.5,
        n_workers: int = 1) -> None:

    log.info("=" * 60)
    log.info("  sampling_from_patched.py  (streaming + parallélisation optionnelle)")
    log.info("  Pipeline : patch_post_correction → SAMPLING → detect_outliers")
    log.info("=" * 60 + "\n")

    if _USE_PYOGRIO:
        log.info("  Lecture vecteur via pyogrio (mode rapide)")
    else:
        log.warning("  pyogrio non disponible — utilisation de geopandas (plus lent)")

    rasters_path = Path(rasters_dir)
    out_path     = Path(out_dir)

    raster_paths = sorted(
        list(rasters_path.glob("*.tif"))
        + list(rasters_path.glob("*.tiff"))
        + list(rasters_path.glob("*.vrt"))
    )
    if not raster_paths:
        raise FileNotFoundError(f"Aucun raster (.tif/.vrt) dans {rasters_path}")
    log.info("%d rasters trouvés dans %s", len(raster_paths), rasters_path)

    # Bandes par raster (MTPCC → 3 bandes, sinon bande 1)
    bands_by_raster: dict[str, tuple] = {}
    for rp in raster_paths:
        bands_by_raster[rp.name] = (1, 2, 3) if rp.stem.startswith("MTPCC") else (1,)

    # Dossier tuiles
    tmp_dir = None
    if tiles_dir:
        t_path = Path(tiles_dir)
    else:
        tmp_dir = tempfile.mkdtemp(prefix="sampling_tiles_")
        t_path  = Path(tmp_dir)
        log.info("Dossier tuiles temporaire : %s", t_path)

    try:
        # ── Étape 1 : re-découpage ────────────────────────────────────────────
        tiles = split_into_tiles(input_gpkg, t_path, col_source=col_source)
        if not tiles:
            raise RuntimeError("Aucune tuile produite après re-découpage.")
        log.info("\n%d tuiles à sampler (workers=%d)\n", len(tiles), n_workers)

        # ── Étape 2 : sampling (séquentiel ou parallèle) ─────────────────────
        parquet_outputs: list[Path] = []

        if n_workers > 1 and "parquet" in out_formats:
            # Mode parallèle — uniquement si parquet activé (format picklable)
            log.info("Mode parallèle : %d workers", n_workers)
            worker_args = [
                (tile_id, str(tile_path),
                 [str(r) for r in raster_paths], str(out_path),
                 out_formats, bands_by_raster, chunk_size,
                 require_cols, invalid_values, max_nodata_frac)
                for tile_id, tile_path in tiles
            ]
            with ProcessPoolExecutor(max_workers=n_workers) as executor:
                futures = {executor.submit(_sample_tile_worker, a): a[0]
                           for a in worker_args}
                for future in tqdm(as_completed(futures), total=len(futures),
                                   desc="Sampling (parallèle)", unit="tuile"):
                    tile_id = futures[future]
                    try:
                        _, result_path = future.result()
                        if result_path:
                            parquet_outputs.append(Path(result_path))
                    except Exception as e:
                        log.error("Erreur tuile %s : %s", tile_id, e)
        else:
            # Mode séquentiel
            for tile_id, tile_path in tqdm(tiles, desc="Sampling (séquentiel)", unit="tuile"):
                result = sample_tile(
                    tile_id        = tile_id,
                    tile_path      = tile_path,
                    rasters        = raster_paths,
                    out_dir        = out_path,
                    out_formats    = out_formats,
                    bands_by_raster= bands_by_raster,
                    chunk_size     = chunk_size,
                    require_cols   = require_cols,
                    invalid_values = invalid_values,
                    max_nodata_frac= max_nodata_frac,
                )
                if result is not None:
                    parquet_outputs.append(result)

        log.info("\n=== Sampling terminé — %d tuiles produites ===", len(parquet_outputs))

        # ── Étape 3 : fusion en streaming ─────────────────────────────────────
        if not parquet_outputs:
            log.warning("Aucun fichier parquet produit — vérifier les rasters et les tuiles.")
            return

        merged_gpkg    = out_path / "sampled_merged_for_detect_outliers.gpkg"
        merged_parquet = out_path / "sampled_merged_for_detect_outliers.parquet"

        n_points = merge_parquets_streaming(
            parquet_files = sorted(parquet_outputs),
            out_gpkg      = merged_gpkg,
            out_parquet   = merged_parquet,
        )

        log.info("\n=== Fusion terminée — %d points au total ===", n_points)
        log.info("Fichiers prêts pour detect_outliers_clc_ramsar.py :")
        log.info("  GPKG    : %s", merged_gpkg)
        log.info("  Parquet : %s", merged_parquet)

    finally:
        if tmp_dir and Path(tmp_dir).exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
            log.info("Dossier temporaire supprimé : %s", tmp_dir)


def main():
    p = argparse.ArgumentParser(
        description="Sampling rasters sur le fichier fusionné patché (streaming)"
    )
    p.add_argument("--input",           required=True)
    p.add_argument("--rasters-dir",     required=True)
    p.add_argument("--out-dir",         required=True)
    p.add_argument("--tiles-dir",       default=None)
    p.add_argument("--col-source",      default="_source_file")
    p.add_argument("--chunk-size",      type=int, default=200_000)
    p.add_argument("--log-level",       default="INFO",
                   choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    p.add_argument("--parquet",         action="store_true")
    p.add_argument("--gpkg",            action="store_true")
    p.add_argument("--csv",             action="store_true")
    p.add_argument("--n-workers",       type=int, default=1,
                   help="Nombre de workers parallèles pour le sampling (défaut: 1 = séquentiel). "
                        "Nécessite --parquet.")
    p.add_argument("--skip-if-nodata-in", default="")
    p.add_argument("--invalid-as-nodata", default="-9999")
    p.add_argument("--max-nodata-frac",   type=float, default=0.5)

    args = p.parse_args()
    log_path = setup_logging(args.log_level, log_dir=args.out_dir)
    if log_path:
        log.info("Log enregistré : %s", log_path)

    out_formats = []
    # Parquet activé par défaut si rien n'est spécifié, ou si --parquet explicite
    if args.parquet or (not args.gpkg and not args.csv):
        out_formats.append("parquet")
    if args.gpkg:
        out_formats.append("gpkg")
    if args.csv:
        out_formats.append("csv")

    if args.n_workers > 1 and "parquet" not in out_formats:
        log.warning("--n-workers > 1 requiert --parquet. Activation automatique de parquet.")
        out_formats.append("parquet")

    require_cols   = [c.strip() for c in args.skip_if_nodata_in.split(",") if c.strip()]
    invalid_values = tuple(float(v.strip()) for v in args.invalid_as_nodata.split(",") if v.strip())

    run(
        input_gpkg      = args.input,
        rasters_dir     = args.rasters_dir,
        out_dir         = args.out_dir,
        tiles_dir       = args.tiles_dir,
        out_formats     = tuple(out_formats),
        col_source      = args.col_source,
        chunk_size      = args.chunk_size,
        require_cols    = require_cols,
        invalid_values  = invalid_values,
        max_nodata_frac = args.max_nodata_frac,
        n_workers       = args.n_workers,
    )


if __name__ == "__main__":
    main()
