# -*- coding: utf-8 -*-
"""
cartoMH_ref_lib.py — Librairie commune du pipeline d'échantillons de référence
================================================================================

Remplace VF_traitement_points_v20260319_clc_primary.py comme source de vérité
pour les fonctions partagées entre :
    - step1_harmonize_sources.py   (harmonisation vers EUNIS niv1/niv2/niv3)
    - step2_apply_crosswalk_export.py  (INPe + crosswalk CLC-Ramsar + export)

Contenu : uniquement les fonctions RÉELLEMENT utilisées par ce nouveau workflow
linéaire (extraites automatiquement par analyse de dépendances du script
original, pas recopiées à la main — voir la conversation associée pour la
méthode). Le code mort déjà identifié dans l'ancien script (apply_clean_
balance_if_enabled, _detect_outliers_iforest, promote_niv2_to_niv3,
enforce_homogenization, validate_eunis_and_niv, summarize_codes,
drop_small_niv3_classes) n'est PAS repris : il n'était jamais appelé.

Les listes DEFAULT_RELICTUELS / DEFAULT_ARTIFICIELS / DEFAULT_SOUTERRAINS /
DEFAULT_IMPROBABLES codées en dur dans l'ancien script ont été retirées :
le filtrage Gayet est désormais piloté EXCLUSIVEMENT par le fichier Excel
référencé via 'niv3_filters_path' dans le catalogue (cf. discussion — à
compléter avec les 90 lignes de gayet_filters.xlsx avant tout run réel).
"""

from __future__ import annotations
import argparse, logging, os, sys, csv
from pathlib import Path
from typing import List, Optional, Tuple, Union
from datetime import datetime

import re
import unicodedata
import numpy as np
import pandas as pd
import geopandas as gpd
from shapely.geometry import Point



try:
    import pyogrio  # type: ignore
    def read_vector(path: Union[str, Path], **kwargs) -> gpd.GeoDataFrame:
        return pyogrio.read_dataframe(str(path), **kwargs)
except Exception:
    def read_vector(path: Union[str, Path], **kwargs) -> gpd.GeoDataFrame:
        return gpd.read_file(str(path), **kwargs)

def ensure_dir(p: Path) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)

def resolve_out_dir(base: Path, out_dir_opt: Optional[Union[str, Path]]) -> Path:
    out_dir = Path(out_dir_opt) if out_dir_opt else (base / "outputs_ech_de_ref")
    if not out_dir.is_absolute(): out_dir = base / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir

def append_manifest(out_dir: Path, typ: str, tile_id: Optional[str], path: Path, n: int) -> None:
    mf = out_dir / "manifest_exports.csv"
    write_header = not mf.exists()
    with mf.open("a", newline="", encoding="utf-8") as f:
        import csv
        w = csv.writer(f, delimiter=";")
        if write_header:
            w.writerow(["timestamp", "type", "tile_id", "filepath", "n_features"])
        w.writerow([datetime.now().isoformat(timespec="seconds"), typ, tile_id or "", path.as_posix(), n])

def safe_to_crs(gdf: gpd.GeoDataFrame, epsg: int) -> gpd.GeoDataFrame:
    if gdf.crs is None:
        gdf = gdf.set_crs(epsg=epsg)
        logging.warning("CRS absent → set_crs(EPSG:%s) sans reprojection (à valider).", epsg)
        return gdf
    if gdf.crs.to_epsg() == epsg: return gdf
    return gdf.to_crs(epsg=epsg)

def read_tiles_from_catalog(cat: dict) -> gpd.GeoDataFrame:
    p = cat.get("tiles_path")
    if not p:
        logging.error("Chemin des tuiles manquant dans 'datasets' (type=tiles).")
        return gpd.GeoDataFrame(geometry=[], crs="EPSG:2154")
    tiles = read_vector(p)
    return safe_to_crs(tiles, 2154)

def log_gdf(gdf, name="gdf", head=3):
    try:
        logging.info("🗺️ %s: %d géom., crs=%s", name, len(gdf), getattr(gdf, "crs", None))
        if head and len(gdf):
            logging.debug("%s.head(%d):\n%s", name, head, gdf.drop(columns=[gdf.geometry.name]).head(head).to_string(max_cols=12))
    except Exception:
        pass

def setup_logging(level="INFO", log_to_file=None):
    handlers = [logging.StreamHandler(sys.stdout)]
    if log_to_file:
        handlers.append(logging.FileHandler(log_to_file, encoding="utf-8"))
    logging.basicConfig(
        level=getattr(logging, level),
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
        force=True,
    )

def _truthy(x) -> bool:
    if x is None: return False
    return str(x).strip().lower() in ("1","true","t","yes","y","oui","o")

def _norm_type(x: str) -> str:
    if x is None: return ""
    t = str(x).strip().lower()
    alias = {
        "inpn_ifn":"inpn_ifn","inpn":"inpn_ifn","ifn":"inpn_ifn",
        "cbn":"cbn","cbna":"cbn",
        "rpg":"rpg",
        "rpg_mapping":"rpg_mapping","mapping":"rpg_mapping",
        "bdtopo_veg":"bdtopo_veg","bd topo veg":"bdtopo_veg","bdtopo":"bdtopo_veg",
        "niv3_filters":"niv3_filters",
        "eunis_to_clc_ramsar":"eunis_to_clc_ramsar",
        "clc_ramsar_mapping":"eunis_to_clc_ramsar",
        "eunis_stability": "eunis_stability",
        "inpe": "inpe",
        "inventaire_national_plans_eau": "inpe",
    }
    alias.update({
    "inpn_crosswalk_dir":"inpn_crosswalk_dir",
    "points_crosswalk_dir":"points_crosswalk_dir",
    })

    return alias.get(t, t)

def load_catalog_xlsx(xlsx_path: Path, base: Path) -> dict:
    if not xlsx_path.exists():
        raise FileNotFoundError(f"Catalogue Excel absent : {xlsx_path}")

    cat = {
        "tiles_path": None,
        "inpn_stations_dir": None,
        "inpn_polygons_csvs": [],
        "inpn_crosswalk_dir": None,
        "points_crosswalk_dir": None,
        "inpn_ifn_dirs": [], "cbn_dirs": [],
        "rpg_path": None, "mapping_xlsx": None,
        "eunis_to_clc_ramsar_path": None,
        "eunis_stability_path": None,
        "inpe_path": None,
        "bdtopo_veg_paths": [], "niv3_filters_path": None, "out_dir": None,
        "demande4348_path": None,
        "corine_crosswalk_path": None,
        "zh_selune_path": None,
        "tourbieres_path": None,
        "demande202_data_paths": [],
        "demande202_shp_path": None,
        "med_eunis_crosswalk_path": None, "demande202_local_crosswalk_path": None,
        "options": {"prefer_continental": True, "exclude_vignes_vergers": True, "drop_non_attribue": False, "exclude_anecdotique": True},
        "run": {"points_only": False, "rpg_sample_frac": 1.0,
                "exclude_improbables": False, "exclude_relictuels": False,
                "exclude_artificiels": False, "exclude_souterrains": False}
    }

    df = pd.read_excel(xlsx_path, sheet_name="datasets", dtype=str)
    for _, r in df.iterrows():
        if not _truthy(r.get("include", 1)): continue
        typ = _norm_type(r.get("type"))
        p = str(r.get("path","")).strip()
        if not p: continue
        pth = Path(p) if Path(p).is_absolute() else (base / p)
        pth = pth.resolve()

        def _to_int(x):
            try: return int(str(x).strip())
            except Exception: return None
        item = {"path": pth.as_posix(),
                "min_year": _to_int(r.get("min_year")),
                "max_year": _to_int(r.get("max_year")),
                "date_col": r.get("date_col")
                }

        if typ == "inpn_ifn": cat["inpn_ifn_dirs"].append(item)
        elif typ == "tiles" and cat["tiles_path"] is None: cat["tiles_path"] = pth.as_posix()
        elif typ == "inpn_stations" and cat["inpn_stations_dir"] is None: cat["inpn_stations_dir"] = item
        elif typ == "inpn_polygons_csv": cat["inpn_polygons_csvs"].append(pth.as_posix())
        elif typ == "inpn_crosswalk_dir" and cat["inpn_crosswalk_dir"] is None: cat["inpn_crosswalk_dir"] = pth.as_posix()
        elif typ == "points_crosswalk_dir" and cat["points_crosswalk_dir"] is None: cat["points_crosswalk_dir"] = pth.as_posix()
        elif typ == "cbn": cat["cbn_dirs"].append(item)
        elif typ == "rpg" and cat["rpg_path"] is None: cat["rpg_path"] = item
        elif typ == "rpg_mapping" and cat["mapping_xlsx"] is None: cat["mapping_xlsx"] = pth.as_posix()
        elif typ == "bdtopo_veg": cat["bdtopo_veg_paths"].append(item)
        elif typ == "niv3_filters" and cat["niv3_filters_path"] is None: cat["niv3_filters_path"] = pth.as_posix()
        elif typ == "eunis_to_clc_ramsar" and cat["eunis_to_clc_ramsar_path"] is None:
            cat["eunis_to_clc_ramsar_path"] = pth.as_posix()
        elif typ == "eunis_stability" and cat.get("eunis_stability_path") is None:
            cat["eunis_stability_path"] = pth.as_posix()
        elif typ == "inpe" and cat.get("inpe_path") is None:
            cat["inpe_path"] = pth.as_posix()
        elif typ == "tourbieres_ddt_cen" and cat.get("tourbieres_path") is None:
            cat["tourbieres_path"] = pth.as_posix()
        elif typ == "demande_4348" and cat.get("demande4348_path") is None:
            cat["demande4348_path"] = pth.as_posix()
        elif typ == "corine_crosswalk" and cat.get("corine_crosswalk_path") is None:
            cat["corine_crosswalk_path"] = pth.as_posix()
        elif typ == "zh_selune" and cat.get("zh_selune_path") is None:
            cat["zh_selune_path"] = pth.as_posix()
        elif typ == "demande_202_data":
            cat["demande202_data_paths"].append(pth.as_posix())
        elif typ == "demande_202_shp" and cat.get("demande202_shp_path") is None:
            cat["demande202_shp_path"] = pth.as_posix()
        elif typ == "med_eunis_crosswalk" and cat.get("med_eunis_crosswalk_path") is None:
            cat["med_eunis_crosswalk_path"] = pth.as_posix()
        elif typ == "demande_202_local_crosswalk" and cat.get("demande202_local_crosswalk_path") is None:
            cat["demande202_local_crosswalk_path"] = pth.as_posix()

    # rpg_options
    try:
        opt = pd.read_excel(xlsx_path, sheet_name="rpg_options")
        if not opt.empty:
            row = opt.iloc[0].to_dict()
            for k in ("prefer_continental","exclude_vignes_vergers","drop_non_attribue","exclude_anecdotique"):
                if k in row:
                    v = row[k]
                    cat["options"][k] = _truthy(v) if isinstance(v, str) else bool(v)
    except Exception:
        pass

    # run_options
    try:
        run = pd.read_excel(xlsx_path, sheet_name="run_options")
        if not run.empty:
            row = run.iloc[0].to_dict()
            def tf(v): return str(v).strip().lower() in ("1","true","yes","y","oui","o")
            if "points_only" in row: cat["run"]["points_only"] = tf(row["points_only"])

            if "rpg_sample_by" in row and str(row["rpg_sample_by"]).strip() not in ("", "nan"):
                cat["run"]["rpg_sample_by"] = str(row["rpg_sample_by"]).strip()

            if "rpg_minority_threshold" in row and str(row["rpg_minority_threshold"]).strip() not in ("", "nan"):
                try:
                    cat["run"]["rpg_minority_threshold"] = int(float(row["rpg_minority_threshold"]))
                except Exception:
                    pass

            # Classes niv3 à conserver à 100% quel que soit leur effectif,
            # même au-dessus de rpg_minority_threshold (ex. classes rares
            # écologiquement prioritaires). Colonne catalogue : liste séparée
            # par des virgules, ex. "I1.5,C1.3,D2.2".
            if "rpg_always_keep_classes" in row and str(row["rpg_always_keep_classes"]).strip() not in ("", "nan"):
                cat["run"]["rpg_always_keep_classes"] = {
                    c.strip() for c in str(row["rpg_always_keep_classes"]).split(",") if c.strip()
                    }

            # Classes clc_ramsar_primary/niv3 à conserver à 100% dans le
            # FILTRE UNIFIÉ de step2 (filter_classes_with_report), quel que
            # soit leur effectif national -- décision explicite (ex. à dire
            # d'expert sur une classe jugée essentielle malgré un effectif
            # sous le seuil), pas un recalcul automatique. Colonne
            # catalogue : liste séparée par des virgules, ex. "421,422,244".
            # Distinct de rpg_always_keep_classes (celui-ci porte sur le RPG
            # seul, en amont, avec ses propres codes niv3/EUNIS).
            if "filtre_unified_always_keep_classes" in row and str(row["filtre_unified_always_keep_classes"]).strip() not in ("", "nan"):
                cat["run"]["filtre_unified_always_keep_classes"] = {
                    c.strip() for c in str(row["filtre_unified_always_keep_classes"]).split(",") if c.strip()
                    }

            if "rpg_sample_frac" in row and str(row["rpg_sample_frac"]).strip()!="":
                cat["run"]["rpg_sample_frac"] = float(row["rpg_sample_frac"])
            for k in ("exclude_improbables","exclude_relictuels","exclude_artificiels","exclude_souterrains"):
                if k in row: cat["run"][k] = tf(row[k])

            if "out_dir" in row and str(row["out_dir"]).strip():
                p = Path(str(row["out_dir"]).strip())
                if not p.is_absolute():
                    p = (base / p).resolve()
                cat["out_dir"] = p.as_posix()

            if "eunis_top_n" in row and str(row["eunis_top_n"]).strip() != "":
                try:
                    cat["run"]["eunis_top_n"] = int(float(row["eunis_top_n"]))
                except Exception:
                    cat["run"]["eunis_top_n"] = 20

            for k in ("stable_max_year", "unstable_max_year"):
                if k in row and str(row[k]).strip() not in ("", "nan"):
                    try: cat["run"][k] = int(float(row[k]))
                    except Exception: pass

            # if "min_samples_niv3" in row and str(row["min_samples_niv3"]).strip() != "":
            #     try:
            #         cat["run"]["min_samples_niv3"] = int(float(row["min_samples_niv3"]))
            #     except Exception:
            #         cat["run"]["min_samples_niv3"] = 50
            # else:
            #     cat["run"]["min_samples_niv3"] = cat["run"].get("min_samples_niv3", 50)

            # --- REMPLACER les lignes 258-264 par ceci ---
            # min_samples_niv3 (rétrocompatibilité : ancien champ = min_samples_niv3)
            for field in ("min_samples_niv3", "min_samples_niv3_global"):
                if field in row and str(row[field]).strip() not in ("", "nan"):
                    try:
                        cat["run"]["min_samples_niv3"] = int(float(row[field]))
                    except Exception:
                        cat["run"]["min_samples_niv3"] = 50

            # Nouveaux paramètres de filtrage
            if "filter_mode_niv3" in row and str(row["filter_mode_niv3"]).strip() not in ("", "nan"):
                cat["run"]["filter_mode_niv3"] = str(row["filter_mode_niv3"]).strip().lower()
            else:
                cat["run"]["filter_mode_niv3"] = "manual"

            if "filter_quantile_niv3" in row and str(row["filter_quantile_niv3"]).strip() not in ("", "nan"):
                try:
                    cat["run"]["filter_quantile_niv3"] = float(row["filter_quantile_niv3"])
                except Exception:
                    cat["run"]["filter_quantile_niv3"] = 0.25
            else:
                cat["run"]["filter_quantile_niv3"] = 0.25

            if "label_col_filter" in row and str(row["label_col_filter"]).strip() not in ("", "nan"):
                cat["run"]["label_col_filter"] = str(row["label_col_filter"]).strip()
            else:
                cat["run"]["label_col_filter"] = "niv3"

    except Exception:
        pass

    return cat

def plot_top_niv3_freq(
    gdf: gpd.GeoDataFrame,
    out_dir: Path,
    top_n: int = 20,
    fname: str = "freq_niv3_top20.png",
    label_col: str = "niv3",
    xlabel: str = "Nombre d'observations",
    ylabel_title: str = "Classe",
) -> None:
    """
    Sauvegarde un histogramme horizontal des top-N valeurs de `label_col` dans out_dir/fname.

    Paramètres
    ----------
    label_col : colonne à représenter.  Par défaut "niv3" (codes EUNIS 2012).
                Passer "clc_ramsar_primary" pour le graphe des classes d'entraînement.
    fname     : nom du fichier de sortie (adapter selon label_col pour éviter l'écrasement).
    """
    import matplotlib.pyplot as plt

    if gdf is None or gdf.empty or label_col not in gdf.columns:
        logging.warning(
            "Impossible de tracer l'histogramme '%s' : gdf vide ou colonne absente.", label_col
        )
        return

    s = gdf[label_col].astype("string").replace("", pd.NA).dropna()
    if s.empty:
        logging.warning("Histogramme '%s' : toutes les valeurs sont vides.", label_col)
        return

    vc = s.value_counts()
    top = vc.head(top_n)
    perc = top / len(s) * 100

    h = max(6, min(12, 0.4 * len(top)))
    fig, ax = plt.subplots(figsize=(10, h))

    top_sorted = top.sort_values(ascending=True)
    perc_sorted = perc.loc[top_sorted.index]

    ax.barh(top_sorted.index, top_sorted.values)
    ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel_title)
    ax.set_title(f"Top {len(top_sorted)} {label_col} (N={len(s):,})")

    for i, (v, p) in enumerate(zip(top_sorted.values, perc_sorted.values)):
        ax.text(v, i, f"  {int(v)} ({p:.1f}%)", va="center")

    fig.tight_layout()
    out_path = out_dir / fname
    fig.savefig(out_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    logging.info("Histogramme '%s' sauvegardé : %s", label_col, out_path)

def _make_geom_id(g: gpd.GeoDataFrame) -> pd.Series:
    if g is None or g.empty:
        return pd.Series([], dtype="string", index=getattr(g, "index", None))
    gg = safe_to_crs(g, 2154)
    wkb_hex = gg.geometry.to_wkb(hex=True)
    hid = pd.util.hash_pandas_object(pd.Series(wkb_hex, index=gg.index), index=False)
    return hid.astype("uint64")

def resolve_multi_label(
    g: gpd.GeoDataFrame,
    label_col: str = "niv3",
    source_col: str = "source",
    strategy: str = "majority",
    report_csv: str | None = None,
) -> gpd.GeoDataFrame:
    """
    Traite les cas où, pour un même point (géométrie identique) et une même source,
    plusieurs labels niv3 sont présents.

    strategy :
      - majority (défaut) : garde le niv3 le plus fréquent (tie -> code le plus petit)
      - drop               : supprime tous les points conflictuels
      - first              : garde la première occurrence
    """
    if g is None or g.empty:
        return g
    if label_col not in g.columns:
        logging.warning("resolve_multi_label: colonne '%s' absente -> skip", label_col)
        return g
    if source_col not in g.columns:
        logging.warning("resolve_multi_label: colonne '%s' absente -> traitement global", source_col)
        g = g.copy()
        g[source_col] = ""

    out = g.copy()
    out = safe_to_crs(out, 2154)

    if "geom_id" not in out.columns:
        out["geom_id"] = _make_geom_id(out)

    out[label_col] = out[label_col].astype("string").fillna("").str.strip()
    out[source_col] = out[source_col].astype("string").fillna("").str.strip()

    grp = (
        out.assign(_lab=out[label_col].replace("", pd.NA))
           .dropna(subset=["_lab"])
           .groupby(["geom_id", source_col])["_lab"]
           .nunique()
    )
    conflicts = grp[grp > 1]
    n_conf = int(conflicts.shape[0])

    if n_conf == 0:
        return out

    logging.warning("Multi-label détectés: %d groupes (geom_id,source) avec >1 %s", n_conf, label_col)

    if report_csv:
        tmp = (
            out[out["geom_id"].isin(conflicts.index.get_level_values(0))]
            .groupby(["geom_id", source_col])
            .agg(
                n_labels=(label_col, lambda s: s.replace("", pd.NA).dropna().nunique()),
                labels=(label_col, lambda s: ",".join(sorted(set(s.replace("", pd.NA).dropna().astype(str))))),
                n_rows=(label_col, "size"),
            )
            .reset_index()
        )
        try:
            tmp.to_csv(report_csv, index=False, encoding="utf-8")
            logging.info("Rapport multi-label écrit: %s (%d lignes)", report_csv, len(tmp))
        except Exception as e:
            logging.warning("Impossible d'écrire le rapport multi-label (%s): %s", report_csv, e)

    if strategy == "drop":
        mask_conf = out.set_index(["geom_id", source_col]).index.isin(conflicts.index)
        n0 = len(out)
        out = out[~mask_conf].copy()
        logging.info("resolve_multi_label[drop]: %d → %d (drop=%d)", n0, len(out), n0 - len(out))
        return out

    if strategy == "first":
        n0 = len(out)
        out = out.sort_values(by=["geom_id", source_col]).drop_duplicates(subset=["geom_id", source_col], keep="first")
        logging.info("resolve_multi_label[first]: %d → %d", n0, len(out))
        return out

    # majority
    counts = (
        out.assign(_lab=out[label_col].replace("", pd.NA))
           .dropna(subset=["_lab"])
           .groupby(["geom_id", source_col, "_lab"])
           .size()
           .rename("n")
           .reset_index()
    )
    counts = counts.sort_values(by=["geom_id", source_col, "n", "_lab"], ascending=[True, True, False, True])
    pick = counts.drop_duplicates(subset=["geom_id", source_col], keep="first")
    pick = pick.rename(columns={"_lab": "_lab_keep"})[["geom_id", source_col, "_lab_keep"]]

    out2 = out.merge(pick, on=["geom_id", source_col], how="left")
    is_conf = out2.set_index(["geom_id", source_col]).index.isin(conflicts.index)

    n0 = len(out2)
    keep_mask = (~is_conf) | (out2[label_col] == out2["_lab_keep"])
    out2 = out2[keep_mask].copy()
    out2 = out2.sort_values(by=["geom_id", source_col]).drop_duplicates(subset=["geom_id", source_col], keep="first")
    out2 = out2.drop(columns=[c for c in ["_lab_keep"] if c in out2.columns])

    logging.info("resolve_multi_label[majority]: %d → %d (drop=%d)", n0, len(out2), n0 - len(out2))
    return gpd.GeoDataFrame(out2, geometry=out.geometry.name, crs=out.crs)

def _detect_tile_id_col(tiles: gpd.GeoDataFrame) -> str | None:
    for k in ("ID", "id", "Id", "tile_id", "TILE_ID"):
        if k in tiles.columns:
            return k
    return None

def assign_unique_tile(points: gpd.GeoDataFrame, tiles: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    if points is None or points.empty:
        return points
    if tiles is None or tiles.empty:
        raise ValueError("assign_unique_tile: tiles vide.")

    pts = safe_to_crs(points, 2154).copy()
    tls = safe_to_crs(tiles, 2154).copy()

    if "geom_id" not in pts.columns:
        pts["geom_id"] = _make_geom_id(pts)

    tid_col = _detect_tile_id_col(tls)
    if tid_col is None:
        tls["_tile_key"] = tls.index.astype("int64")
        tid_col = "_tile_key"

    j = gpd.sjoin(
        pts[["geom_id", pts.geometry.name]],
        tls[[tid_col, tls.geometry.name]],
        how="left",
        predicate="within"
    )

    if j.empty:
        pts["tile_id_assigned"] = ""
        return pts

    j = j[["geom_id", tid_col]].copy()

    key = j[tid_col]
    j["_knum"] = pd.to_numeric(key, errors="coerce")
    j["_kstr"] = key.astype("string").fillna("")

    import numpy as np
    j["_knum_sort"] = j["_knum"].fillna(np.inf)

    j = j.sort_values(by=["geom_id", "_knum_sort", "_kstr"], ascending=[True, True, True])
    pick = j.drop_duplicates(subset=["geom_id"], keep="first")[["geom_id", tid_col]].copy()
    pick = pick.rename(columns={tid_col: "tile_id_assigned"})
    pick["tile_id_assigned"] = pick["tile_id_assigned"].astype("string").fillna("")

    out = pts.merge(pick, on="geom_id", how="left")

    n0 = len(out)
    out = out[out["tile_id_assigned"] != ""].copy()
    logging.info("Assign unique tile: %d → %d (dropped outside tiles: %d)", n0, len(out), n0 - len(out))
    return out

def apply_inpn_typo_crosswalk(attribs: pd.DataFrame, crosswalk_dir: Path) -> pd.DataFrame:
    habref = pd.read_csv(crosswalk_dir/"HABREF_60.csv", sep=";", encoding="utf-8")
    cor_HIC = pd.read_csv(crosswalk_dir/"CRSP_HIC_EUNIS_2008_70.csv", sep=";", encoding="utf-8")
    cor_CB  = pd.read_csv(crosswalk_dir/"CRSP_CB_EUNIS_2012_70.csv",   sep=";", encoding="utf-8")
    cor_cah = pd.read_csv(crosswalk_dir/"CRSP_CH_CB_70.csv",           sep=";", encoding="utf-8")
    cor_pvf = pd.read_csv(crosswalk_dir/"CRSP_PVF1_HIC_60.csv",        sep=";", encoding="utf-8")

    cor_HIC = cor_HIC[cor_HIC["LB_TYPE_REL"].isin(["<","=","#"])]
    cor_CB  = cor_CB [cor_CB ["LB_TYPE_REL"].isin(["<","="])]

    tmp = cor_cah["CD_HAB_ENTRE"].value_counts()
    cor_cah = cor_cah[cor_cah["CD_HAB_ENTRE"].isin(tmp[tmp==1].index) & cor_cah["CD_HAB_SORTIE"].notna()]

    tmp = cor_pvf["CD_HAB_ENTRE"].value_counts()
    cor_pvf = cor_pvf[cor_pvf["CD_HAB_ENTRE"].isin(tmp[tmp==1].index) & cor_pvf["CD_HAB_SORTIE"].notna()]

    if "cd_hab" not in attribs.columns or "id_station" not in attribs.columns:
        logging.warning("apply_inpn_typo_crosswalk: colonnes requises absentes (cd_hab/id_station).")
        return pd.DataFrame(columns=["id_station","code_EUNIS","nom_EUNIS"])

    j = attribs.merge(habref, left_on="cd_hab", right_on="CD_HAB", how="inner")
    j = j[["cd_hab","id_station","nom_habitat","nom_typo","LB_CODE","LB_HAB_EN","NIVEAU","CD_HAB_SUP"]]

    data_cb     = j[j["nom_typo"]=="CORINE_biotopes"]
    data_eunis  = j[j["nom_typo"]=="EUNIS_2012"]
    data_cahiers= j[j["nom_typo"]=="Cahiers_d'habitats"]
    data_pvf1   = j[j["nom_typo"]=="Prodrome_des_végétations_de_France_(PVF1)"]
    data_hic    = j[j["nom_typo"]=="Habitats_d'intérêt_communautaire"]

    cb_eu   = data_cb.merge(cor_CB,  left_on="cd_hab", right_on="CD_HAB_ENTRE", how="inner")
    cah_cb  = data_cahiers.merge(cor_cah, left_on="cd_hab", right_on="CD_HAB_ENTRE", how="inner")
    cah_eu  = cah_cb.merge(cor_CB,  left_on="CD_HAB_SORTIE", right_on="CD_HAB_ENTRE", how="inner")
    pvf_hic = data_pvf1.merge(cor_pvf, left_on="cd_hab", right_on="CD_HAB_ENTRE", how="inner")
    pvf_eu  = pvf_hic.merge(cor_HIC, left_on="CD_HAB_SORTIE", right_on="CD_HAB_ENTRE", how="inner")
    hic_eu  = data_hic.merge(cor_HIC, left_on="cd_hab", right_on="CD_HAB_ENTRE", how="inner")

    def _sel(df, code_col, name_col):
        if df.empty:
            return pd.DataFrame(columns=["id_station","code_EUNIS","nom_EUNIS"])
        return pd.DataFrame({
            "id_station": df["id_station"].astype("string"),
            "code_EUNIS": df[code_col].astype("string"),
            "nom_EUNIS":  df[name_col].astype("string")
        })

    out = pd.concat([
        _sel(cb_eu,   "LB_CODE_SORTIE",   "LB_HAB_SORTIE"),
        _sel(data_eunis, "LB_CODE",       "nom_habitat"),
        _sel(cah_eu,  "LB_CODE_SORTIE_y", "LB_HAB_SORTIE_y"),
        _sel(pvf_eu,  "LB_CODE_SORTIE_y", "LB_HAB_SORTIE_y"),
        _sel(hic_eu,  "LB_CODE_SORTIE",   "LB_HAB_SORTIE"),
    ], ignore_index=True)

    out = out.dropna(subset=["code_EUNIS"])
    out = out[out["code_EUNIS"].str.len() > 3]
    out["niv3"] = out["code_EUNIS"].str[:4]
    out = out.drop_duplicates(subset=["id_station","niv3"])
    return out[["id_station","code_EUNIS","nom_EUNIS"]]

def load_med_eunis_crosswalk(candidates: list, cd_typo_entre: int = 32,
                              cd_typo_sortie: int = 7) -> dict:
    """
    Charge le crosswalk officiel NatHab-Med (cd_typo=32) -> EUNIS 2012
    (cd_typo=7) depuis la table CRSP_MED_EUNIS (SPN-MNHN, Michez et al. 2015,
    mise à jour 2022). Cherche parmi les chemins fournis un fichier dont le
    nom contient 'MED_EUNIS' (motif de nom, schéma non figé à l'avance --
    cf. load_corine_to_eunis_crosswalk).

    Règle de désambiguïsation (un cd_hab NatHab-Med peut avoir plusieurs
    codes EUNIS de sortie -- relation '=', '>' ou '<') :
      1. Troncature du code EUNIS de sortie au niveau 3 (ex. 'A1.14' -> 'A1.1').
      2. Un seul niv3 distinct après troncature -> retenu, non ambigu.
      3. Sinon, une ligne LB_TYPE_REL == '=' existe -> son niv3 retenu.
      4. Sinon, majorité stricte parmi les niv3 candidats -> celui-ci retenu.
      5. Sinon (égalité stricte, ex. coralligène A4.2/A4.3 1 contre 1)
         -> premier niv3 rencontré retenu comme primary, is_ambiguous=True,
         alternatives listées -- à vérifier avec un expert (Anis) avant
         utilisation en modélisation, sur le même principe que la colonne
         is_ambiguous de eunis_to_clc_ramsar_singlecode_for_modeled.xlsx.

    Retourne un dict {cd_hab: {"eunis_niv3": str, "is_ambiguous": bool,
    "alternatives": list[str], "n_candidats": int}}, vide si rien
    d'exploitable trouvé (dans ce cas, les lignes NatHab-Med résolues HabRef
    seront ignorées, avec un warning explicite, pas une erreur silencieuse).
    """
    import re
    import pandas as pd

    def to_niv3(code: str) -> str:
        m = re.match(r"^([A-Za-z]\d+\.\d)", str(code))
        return m.group(1) if m else str(code)

    files_to_try = []
    for c in candidates:
        if not c:
            continue
        p = Path(c)
        if p.is_dir():
            files_to_try.extend(sorted(p.glob("*MED_EUNIS*")))
        elif p.is_file():
            files_to_try.append(p)

    needed_cols = {"CD_TYPO_ENTRE", "CD_HAB_ENTRE", "CD_TYPO_SORTIE",
                   "LB_CODE_SORTIE", "LB_TYPE_REL"}

    for f in files_to_try:
        try:
            if f.suffix.lower() in (".xlsx", ".xls"):
                sheets = pd.read_excel(f, sheet_name=None)
                sheet_name = next(
                    (k for k in sheets if "MED_EUNIS" in k.upper()), None
                )
                df = sheets[sheet_name] if sheet_name else next(iter(sheets.values()))
            elif f.suffix.lower() == ".csv":
                df = pd.read_csv(f, sep=None, engine="python")
            else:
                continue
        except Exception as e:
            logging.warning("  [demande_202] Lecture crosswalk MED_EUNIS échouée sur %s : %s", f, e)
            continue

        if not needed_cols.issubset(df.columns):
            logging.warning(
                "  [demande_202] %s ne contient pas les colonnes attendues %s -- ignoré.",
                f, needed_cols
            )
            continue

        sub = df[
            (df["CD_TYPO_ENTRE"] == cd_typo_entre) & (df["CD_TYPO_SORTIE"] == cd_typo_sortie)
        ].copy()
        if sub.empty:
            logging.warning(
                "  [demande_202] %s ne contient aucune ligne CD_TYPO_ENTRE=%s / "
                "CD_TYPO_SORTIE=%s -- ignoré.", f, cd_typo_entre, cd_typo_sortie
            )
            continue

        sub["niv3"] = sub["LB_CODE_SORTIE"].map(to_niv3)

        mapping = {}
        n_ambigus = 0
        for cd_hab, g in sub.groupby("CD_HAB_ENTRE"):
            niv3_uniques = g["niv3"].unique().tolist()

            if len(niv3_uniques) == 1:
                mapping[cd_hab] = {
                    "eunis_niv3": niv3_uniques[0], "is_ambiguous": False,
                    "alternatives": [], "n_candidats": len(g),
                }
                continue

            eq = g[g["LB_TYPE_REL"] == "="]
            if eq["niv3"].nunique() == 1:
                primary = eq["niv3"].iloc[0]
                mapping[cd_hab] = {
                    "eunis_niv3": primary, "is_ambiguous": False,
                    "alternatives": [x for x in niv3_uniques if x != primary],
                    "n_candidats": len(g),
                }
                continue

            counts = g["niv3"].value_counts()
            if len(counts) > 1 and counts.iloc[0] > counts.iloc[1]:
                primary = counts.index[0]
                mapping[cd_hab] = {
                    "eunis_niv3": primary, "is_ambiguous": False,
                    "alternatives": [x for x in niv3_uniques if x != primary],
                    "n_candidats": len(g),
                }
                continue

            # égalité stricte -- vraie ambiguïté (typiquement un gradient
            # d'exposition aux vagues non capturé par NatHab-Med : RMI,
            # algues infralittorales, coralligène). Pas de base pour choisir
            # un niv3 précis -> rétrogradé en niv2 (ex. 'A1.14'/'A1.23'/'A1.34'
            # -> 'A1'), plus honnête qu'un pick arbitraire. Le niv2 est
            # récupéré côté step1 via clean_to_valid_eunis_niv3_with_promotion
            # (promote=True), qui réintègre ces points avec niv3:=niv2 au lieu
            # de les faire disparaître silencieusement.
            niv2_match = re.match(r"^([A-Za-z]\d+)", niv3_uniques[0])
            niv2 = niv2_match.group(1) if niv2_match else niv3_uniques[0]
            mapping[cd_hab] = {
                "eunis_niv3": niv2, "is_ambiguous": True,
                "alternatives": niv3_uniques, "n_candidats": len(g),
            }
            n_ambigus += 1

        logging.info(
            "  [demande_202] Crosswalk NatHab-Med->EUNIS chargé depuis %s "
            "(%d cd_hab résolus, %d ambigus -- cf. clé 'is_ambiguous').",
            f, len(mapping), n_ambigus
        )
        return mapping

    logging.warning(
        "  [demande_202] Aucun fichier CRSP_MED_EUNIS trouvé/exploitable parmi %s. "
        "Les observations NatHab-Med résolues HabRef seront ignorées faute de crosswalk.",
        [str(c) for c in candidates if c]
    )
    return {}

# Nomenclatures locales (sans résolution HabRef) de demande_202, traitées via
# le crosswalk maison nom_cite -> EUNIS niv3 (cf. load_demande202_local_crosswalk).
# Valeurs exactes vérifiées via repr() sur les données -- attention à l'espace
# final sur la première (confirmé réel, pas une faute de frappe).
DEMANDE202_TYPOLOGIES_LOCALES = {
    "Habitats marins de la Rivière d'Etel ",
    "Récifs d'hermelles de la façade Ouest du Cotentin",
    "Herbiers de zostères du Finistère",
}

# Nomenclature résolue HabRef traitée via le crosswalk officiel CRSP_MED_EUNIS_70
# (SPN-MNHN, Michez et al. 2015 rev. 2022) -- cf. load_med_eunis_crosswalk.
DEMANDE202_NATHABMED_TYPO = "NatHab-Méditerranée"


def load_demande202_local_crosswalk(xlsx_path) -> dict:
    """
    Charge le crosswalk maison (nom_typo_cite, nom_cite) -> EUNIS niv3 construit
    pour les 3 typologies locales de demande_202 sans résolution HabRef
    (Etel, hermelles, zostères Finistère). Indexé sur du TEXTE exact, pas un
    code -- code_hab_cite n'est pas stable d'une campagne à l'autre (constaté
    sur les données, cf. discussion).

    Les lignes sans eunis_2012_niv3 renseigné (anthropique, mosaïques 'x',
    points d'absence "Pas d'herbier"...) sont ignorées ici : pas d'entrée
    dans le dict retourné pour ces (nom_typo_cite, nom_cite), donc ignorées
    en aval (comportement identique à une non-correspondance).

    Retourne {(nom_typo_cite, nom_cite): eunis_niv3}.
    """
    import pandas as pd

    if not xlsx_path or not Path(xlsx_path).is_file():
        logging.warning("  [demande_202] Crosswalk local introuvable : %s -- "
                         "lignes Etel/hermelles/zostères ignorées.", xlsx_path)
        return {}

    df = pd.read_excel(xlsx_path, dtype=str)
    needed = {"source_typo", "nom_cite", "eunis_2012_niv3"}
    if not needed.issubset(df.columns):
        logging.error("  [demande_202] %s ne contient pas les colonnes attendues %s.",
                       xlsx_path, needed)
        return {}

    df = df[df["eunis_2012_niv3"].notna() & (df["eunis_2012_niv3"].str.strip() != "")]
    mapping = {
        (row["source_typo"], row["nom_cite"]): row["eunis_2012_niv3"].strip()
        for _, row in df.iterrows()
    }
    logging.info("  [demande_202] Crosswalk local chargé depuis %s (%d entrées).",
                 xlsx_path, len(mapping))
    return mapping


# load_med_eunis_crosswalk() : voir fichier séparé load_med_eunis_crosswalk.py
# (déjà livré et testé) -- à coller ici aussi, juste après la fonction
# ci-dessus.

def _looks_like_eunis2012(s: pd.Series) -> float:
    first = (
        s.astype("string")
         .str.upper().str.strip()
         .str.replace(r"[,/].*$", "", regex=True)
         .str.replace(r"\(.*\)$", "", regex=True)
    )
    ok = first.str.match(r"^[A-Z][A-Z0-9](?:\.[A-Z0-9])?$", na=False) & ~first.str.startswith("X", na=False)
    return ok.mean()


def convert_eunis_2022_to_2012(df: pd.DataFrame, crosswalk_dir: Path, col_in: str="EUNIS_2022") -> pd.DataFrame:
    if col_in not in df.columns:
        return pd.DataFrame(index=df.index, columns=["code_EUNIS", "nom_EUNIS"])

    s = (
        df[col_in]
        .astype("string")
        .str.replace(r"[^\w\s]", "", regex=True)
        .str.strip()
    )
    tmp = pd.DataFrame({"_rowid": df.index, col_in: s})

    cor1 = pd.read_csv(crosswalk_dir / "compile_corr_EUNIS_2021_2012_v2.csv", sep=";", encoding="utf-8")
    cor1 = cor1[["EUNIS.2021.code", "EUNIS.2012.code"]].dropna()
    cor1 = cor1.drop_duplicates(subset=["EUNIS.2021.code"], keep="first")

    j1 = tmp.merge(cor1, left_on=col_in, right_on="EUNIS.2021.code", how="left")
    j1 = j1.drop_duplicates(subset=["_rowid"], keep="first")

    cor2 = pd.read_csv(crosswalk_dir / "CRSP_EUNIS_2022_2012_70.csv", sep=";", encoding="utf-8")
    cor2 = cor2[["LB_CODE_SORTIE", "LB_HAB_SORTIE"]].dropna()
    cor2 = cor2.drop_duplicates(subset=["LB_CODE_SORTIE"], keep="first")

    j2 = j1.merge(cor2, left_on="EUNIS.2012.code", right_on="LB_CODE_SORTIE", how="left")

    res = pd.DataFrame(index=df.index, columns=["code_EUNIS", "nom_EUNIS"])
    j2 = j2.set_index("_rowid")
    res.loc[j2.index, "code_EUNIS"] = j2["EUNIS.2012.code"].astype("string")
    res.loc[j2.index, "nom_EUNIS"]  = j2["LB_HAB_SORTIE"].astype("string")

    return res

def load_eunis2012_to_clc_ramsar_mapping(xlsx_path: str | Path) -> pd.DataFrame:
    xlsx_path = Path(xlsx_path)
    if not xlsx_path.exists():
        raise FileNotFoundError(f"Mapping CLC-Ramsar introuvable: {xlsx_path}")

    m = pd.read_excel(xlsx_path, dtype=str)

    need = {"EUNIS_NIV3", "clc_ramsar_primary"}
    if not need.issubset(set(m.columns)):
        raise KeyError(f"Colonnes attendues {need}, trouvées: {set(m.columns)}")

    m["EUNIS_NIV3"] = m["EUNIS_NIV3"].astype("string").fillna("").str.strip().str.upper()
    m["clc_ramsar_primary"] = m["clc_ramsar_primary"].astype("string").fillna("").str.strip()

    m = m[(m["EUNIS_NIV3"] != "") & (m["clc_ramsar_primary"] != "")].copy()

    dup = (
        m.groupby("EUNIS_NIV3")["clc_ramsar_primary"].nunique().rename("n").reset_index()
    )
    prob = dup[dup["n"] > 1]
    if len(prob) > 0:
        logging.warning(
            "Mapping CLC-Ramsar: %d codes EUNIS_NIV3 ont plusieurs clc_ramsar_primary. "
            "On garde la 1ère occurrence. Ex: %s",
            len(prob),
            ", ".join(prob["EUNIS_NIV3"].head(5).tolist())
        )

    m = m.sort_values(["EUNIS_NIV3", "clc_ramsar_primary"]).drop_duplicates(
        subset=["EUNIS_NIV3"], keep="first"
    )

    return m[["EUNIS_NIV3", "clc_ramsar_primary"]]

def apply_eunis2012_to_clc_ramsar(
    gdf: gpd.GeoDataFrame,
    mapping_df: pd.DataFrame,
    eunis_niv3_col: str = "niv3",
    out_col: str = "clc_ramsar_primary",
) -> gpd.GeoDataFrame:
    if gdf is None or gdf.empty:
        return gdf
    if eunis_niv3_col not in gdf.columns:
        logging.warning("apply_eunis2012_to_clc_ramsar: colonne '%s' absente.", eunis_niv3_col)
        g = gdf.copy()
        g[out_col] = ""
        return g

    g = gdf.copy()
    key = g[eunis_niv3_col].astype("string").fillna("").str.strip().str.upper()

    m = mapping_df.copy()
    map_series = m.set_index("EUNIS_NIV3")["clc_ramsar_primary"]

    g[out_col] = key.map(map_series).fillna("").astype("string")
    return g

_INPE_NATURE_TO_CLC = {
    # Mares et lacs eau douce → plan d'eau intérieur (classe parent 512)
    ("Mare",    False): "512",
    ("Lac",     False): "512",
    # Mares et lacs salins → plan d'eau intérieur par défaut (effectifs trop faibles)
    ("Mare",    True):  "512",
    ("Lac",     True):  "512",
    # Lagunes côtières saumâtres/salées → 521 Coastal lagoons (nouvelle classe)
    ("Lagune",  True):  "521",
    # Lagunes côtières eau douce (8 entités, probablement erreurs) → 521 par défaut
    ("Lagune",  False): "521",
    # Marais eau douce → marais intérieurs (classe parent 411)
    ("Marais",  False): "411",
    # Marais saumâtres/salés → salt marshes (421, le plus proche dans primary)
    ("Marais",  True):  "421",
}

_INPE_NATURES_KEEP = {"Mare", "Lac", "Lagune", "Marais"}

def load_inpe_clc_native(
    gpkg_path: str | Path,
    points_only: bool = True,
) -> gpd.GeoDataFrame:
    """
    Charge l'INPe (GPKG), filtre les natures naturelles d'intérêt,
    attribue directement clc_ramsar_primary sans passer par EUNIS.
    Retourne un GeoDataFrame de points (centroïdes si polygones).
    """
    p = Path(gpkg_path)
    if not p.exists():
        raise FileNotFoundError(f"INPe GPKG introuvable : {p}")

    logging.info("INPe: lecture %s", p.name)
    gdf = read_vector(p)
    gdf = safe_to_crs(gdf, 2154)
    n0 = len(gdf)

    # Filtre nature d'intérêt + origine non artificielle
    # (Lac, Lagune, Marais sont tous à origine != Artificielle d'après les stats)
    nat_mask = gdf["nature"].isin(_INPE_NATURES_KEEP)
    orig_mask = gdf["origine"].fillna("").str.lower() != "artificielle"
    gdf = gdf[nat_mask & orig_mask].copy()
    logging.info("INPe: %d → %d après filtre nature/origine", n0, len(gdf))

    # Attribution clc_ramsar_primary
    salinite = gdf["salinite"].fillna(False).astype(bool)
    nature   = gdf["nature"].astype("string")

    clc_codes = []
    for nat, sal in zip(nature, salinite):
        key = (nat, bool(sal))
        clc_codes.append(_INPE_NATURE_TO_CLC.get(key, ""))
    gdf["clc_ramsar_primary"] = clc_codes

    # Colonnes EUNIS vides (source native CLC)
    gdf["EUNIS_CODE"] = ""
    gdf["niv1"]       = ""
    gdf["niv2"]       = ""
    gdf["niv3"]       = ""
    gdf["source"]     = "inpe"

    # Log distribution
    logging.info(
        "INPe: distribution clc_ramsar_primary:\n%s",
        gdf["clc_ramsar_primary"].value_counts().to_string()
    )

    # Centroïdes si polygones
    if points_only and not gdf.geometry.geom_type.isin(["Point","MultiPoint"]).all():
        gdf = gdf.copy()
        gdf["geometry"] = gdf.geometry.centroid
        logging.info("INPe: géométries converties en centroïdes")

    gdf["_clc_native"] = gdf["clc_ramsar_primary"]

    # Garder uniquement les colonnes utiles
    keep_cols = ["geometry", "source", "niv1", "niv2", "niv3",
             "EUNIS_CODE", "clc_ramsar_primary", "_clc_native",
             "nature", "salinite", "superficie"]
    keep_cols = [c for c in keep_cols if c in gdf.columns]

    # Dédoublonnage sur centroïde + classe CLC
    n_before = len(gdf)
    gdf["_geom_wkt"] = gdf.geometry.apply(lambda g: g.wkt if g else "")
    gdf = gdf.drop_duplicates(subset=["_geom_wkt", "clc_ramsar_primary"])
    gdf = gdf.drop(columns=["_geom_wkt"])
    logging.info("INPe: dédoublonnage -> %d → %d", n_before, len(gdf))

    return gdf[keep_cols].reset_index(drop=True)

def _guess_year_column(df: pd.DataFrame) -> Optional[str]:
    low = {c.lower(): c for c in df.columns}

    preferred = [
        "annee","année","year","an",
        "annee_releve","annee_observation","year_obs","annee_obs",
        "date","date_obs","date_observation","date_releve","obs_date",
        "date_debut","datedebut","date_deb",
        "date_fin","datefin",
        "date_releve_debut","date_releve_fin",
        "date_debut_obs","date_fin_obs", "date_col"
    ]
    for k in preferred:
        if k in low:
            return low[k]

    candidates = []
    for c in df.columns:
        cl = c.lower()
        if ("date" in cl) or ("année" in cl) or ("annee" in cl) or ("year" in cl) or ("an_" in cl) or (cl == "an"):
            candidates.append(c)

    best, best_score = None, 0.0
    for c in candidates:
        s = df[c]
        dt = pd.to_datetime(s, errors="coerce")
        score_dt = 1.0 - dt.isna().mean()
        yr = pd.to_numeric(s, errors="coerce")
        score_yr = 1.0 - yr.isna().mean()
        score = max(score_dt, score_yr)
        if score > best_score and score >= 0.2:
            best, best_score = c, score

    return best

def _filter_by_year(df: pd.DataFrame, min_year: Optional[int], max_year: Optional[int], date_col: Optional[str]=None) -> pd.DataFrame:
    if min_year is None and max_year is None: return df
    col = None
    if date_col:
        for cand in str(date_col).split("|"):
            cand = cand.strip()
            if cand in df.columns:
                col = cand
                break

    if col is None:
        col = _guess_year_column(df)

    if col is None:
        logging.warning(
        "Filtre année demandé mais aucune colonne date/année détectée. date_col param='%s'. Colonnes dispo=%s",
        date_col, list(df.columns)[:20]
        )
        return df

    s = df[col]
    try:
        year = pd.to_datetime(s, errors="coerce", dayfirst=True).dt.year
        if year.isna().mean() > 0.5: year = pd.to_numeric(s, errors="coerce")
    except Exception:
        year = pd.to_numeric(s, errors="coerce")
    mask = pd.Series(True, index=df.index)
    if min_year is not None: mask &= (year >= min_year)
    if max_year is not None: mask &= (year <= max_year)
    logging.info(
        "Filtre années (%s–%s) via colonne '%s' -> %d → %d",
        min_year, max_year, col, len(df), int(mask.sum())
    )
    return df[mask]

def load_eunis_stability_index(xlsx_path: str | Path) -> dict[str, bool]:
    """
    Charge la colonne STABLE (TRUE/FALSE) depuis EUNIS_stabilite_scoring_RF.xlsx.
    Retourne un dict {niv3_code: True/False}.
    Codes absents = False (conservateur).
    """
    p = Path(xlsx_path)
    if not p.exists():
        logging.warning("Stability index absent: %s — filtrage uniforme appliqué.", p)
        return {}
    df = pd.read_excel(p, sheet_name="Stabilité_EUNIS_scoring", dtype=str)
    # colonnes attendues: C (niv3), M (STABLE)
    if "Code\nNiv.3" not in df.columns or "STABLE\n(≥67%)" not in df.columns:
        # fallback: prendre col index 2 et 12
        df.columns = [f"col{i}" for i in range(len(df.columns))]
        niv3_col, stable_col = "col2", "col12"
    else:
        niv3_col  = "Code\nNiv.3"
        stable_col = "STABLE\n(≥67%)"
    df[niv3_col]   = df[niv3_col].astype(str).str.strip().str.upper()
    df[stable_col] = df[stable_col].astype(str).str.strip().str.upper()
    return dict(zip(df[niv3_col], df[stable_col] == "TRUE"))

def _filter_by_year_eunis_aware(
    df: pd.DataFrame,
    min_year: int | None,
    max_year: int | None,
    date_col: str | None,
    stability_index: dict[str, bool],
    niv3_col: str = "niv3",
    stable_max_year: int | None = None,   # ex: None = pas de limite pour STABLE=TRUE
    unstable_max_year: int | None = None, # ex: 2018 = seuil strict pour STABLE=FALSE
) -> pd.DataFrame:
    """
    Applique un filtre temporel différencié selon la stabilité EUNIS :
    - STABLE=TRUE  → min_year seulement (ou stable_max_year si fourni)
    - STABLE=FALSE → min_year + unstable_max_year (plus strict)
    Si stability_index vide → comportement identique à _filter_by_year (rétro-compatible).
    """
    if not stability_index:
        return _filter_by_year(df, min_year, max_year, date_col)

    if niv3_col not in df.columns:
        logging.warning("_filter_by_year_eunis_aware: colonne '%s' absente → filtre uniforme.", niv3_col)
        return _filter_by_year(df, min_year, max_year, date_col)

    stable_mask = df[niv3_col].astype(str).str.strip().str.upper().map(
        lambda c: stability_index.get(c, False)  # absent = conservateur
    )

    df_stable   = _filter_by_year(df[stable_mask],  min_year, stable_max_year,   date_col)
    df_unstable = _filter_by_year(df[~stable_mask], min_year, unstable_max_year, date_col)

    n_in = len(df)
    out = pd.concat([df_stable, df_unstable], ignore_index=True)
    logging.info(
        "Filtre EUNIS-aware: %d total → %d stable (max_yr=%s) + %d instable (max_yr=%s)",
        n_in, len(df_stable), stable_max_year, len(df_unstable), unstable_max_year
    )
    return out

def ensure_niv_columns(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    if gdf.empty:
        g = gpd.GeoDataFrame(geometry=[], crs="EPSG:2154")
        for c in ("niv3","niv2","niv1"): g[c] = pd.Series([], dtype="string")
        return g

    g = gdf.copy()

    lowmap = {c.lower(): c for c in g.columns}
    for want in ("niv3","niv2","niv1"):
        if want not in g.columns:
            if want in lowmap:
                g = g.rename(columns={lowmap[want]: want})

    cand = [
        c for c in g.columns
        if c.lower() in (
            "eunis_code", "code_eunis", "eunis", "eunis_map",
            "eunis3", "eunis_niv3", "niv3_eunis", "eunis_c"
        )
    ]
    code_col = cand[0] if cand else None

    def _first_code_for_niv_columns(val: str) -> str:
        if pd.isna(val) or not val: return ""
        return str(val).split(",")[0].strip()

    if code_col is not None:
        code = g[code_col].astype("string").fillna("").map(_first_code_for_niv_columns).str.upper()

        for c in ("niv3","niv2","niv1"):
            if c not in g.columns:
                g[c] = ""

        empty3 = g["niv3"].isna() | (g["niv3"].astype("string") == "")
        empty2 = g["niv2"].isna() | (g["niv2"].astype("string") == "")
        empty1 = g["niv1"].isna() | (g["niv1"].astype("string") == "")

        g.loc[empty3, "niv3"] = code.str.extract(r"^([A-Z]\d\.[0-9A-Z])", expand=False).fillna("")
        g.loc[empty2, "niv2"] = code.str.extract(r"^([A-Z]\d)",             expand=False).fillna("")
        g.loc[empty1, "niv1"] = code.str.extract(r"^([A-Z])",               expand=False).fillna("")
    else:
        for c in ("niv3","niv2","niv1"):
            if c not in g.columns:
                g[c] = ""

    for c in ("niv3","niv2","niv1"):
        g[c] = g[c].astype("string")

    return g

def apply_niv3_exclude(gdf: gpd.GeoDataFrame, exclude_set: set[str]) -> gpd.GeoDataFrame:
    if not exclude_set or gdf.empty or "niv3" not in gdf.columns: return gdf
    return gdf[~gdf["niv3"].isin(exclude_set)]

def load_gayet_filters_excel(path: Path) -> dict[str,set[str]]:
    if not path.exists():
        logging.warning("Fichier niv3_filters introuvable: %s", path)
        return {"improbables": set(), "relictuels": set(), "artificiels": set(), "souterrains": set()}
    try:
        df = pd.read_excel(path, sheet_name=0, dtype=str)
    except Exception as e:
        logging.warning("Lecture Excel Gayet impossible (%s): %s", path, e)
        return {"improbables": set(), "relictuels": set(), "artificiels": set(), "souterrains": set()}

    def _col(df, names):
        low = {c.lower(): c for c in df.columns}
        for n in names:
            if n.lower() in low: return low[n.lower()]
        return None

    c_niv3 = _col(df, ["niv3","code","eunis_niv3","eunis3"])
    if not c_niv3:
        logging.warning("Excel Gayet: colonne 'niv3' introuvable.")
        return {"improbables": set(), "relictuels": set(), "artificiels": set(), "souterrains": set()}

    code = df[c_niv3].astype(str).str.strip().str.upper()
    res = {"improbables": set(), "relictuels": set(), "artificiels": set(), "souterrains": set()}

    for cat, cols in {
        "improbables": ["improbable","improbables"],
        "relictuels": ["relictuel","relictuels"],
        "artificiels": ["artificiel","artificiels"],
        "souterrains": ["souterrain","souterrains"],
    }.items():
        c = _col(df, cols)
        if c:
            mask = df[c].astype(str).str.strip().str.lower().isin(("1","true","yes","y","oui","o"))
            res[cat].update(code[mask].tolist())

    c_cat = _col(df, ["categorie","category","cat"])
    c_act = _col(df, ["action","exclude","exclure"])
    if c_cat and c_act:
        m = df[c_act].astype(str).str.strip().str.lower().isin(("exclude","exclure","1","yes","true","oui","o"))
        sub = df[m]
        cat_map = {
            "improbable":"improbables","improbables":"improbables",
            "relictuel":"relictuels","relictuels":"relictuels",
            "artificiel":"artificiels","artificiels":"artificiels",
            "souterrain":"souterrains","souterrains":"souterrains",
        }
        for _, r in sub.iterrows():
            cat_norm = cat_map.get(str(r[c_cat]).strip().lower())
            if cat_norm: res[cat_norm].add(str(r[c_niv3]).strip().upper())
    return res

def polygons_to_points(gdf: gpd.GeoDataFrame, method: str = "point_on_surface") -> gpd.GeoDataFrame:
    if gdf.empty:
        return gpd.GeoDataFrame(geometry=[], crs="EPSG:2154")

    g = safe_to_crs(gdf, 2154).copy()

    if method in ("point_on_surface", "representative_point", "rep"):
        g.set_geometry(g.geometry.representative_point(), inplace=True)
    elif method == "centroid":
        g.set_geometry(g.geometry.centroid, inplace=True)
    else:
        raise ValueError(f"méthode inconnue: {method}")

    return g

def polygons_only_to_points_if_needed(g: gpd.GeoDataFrame, points_only: bool) -> gpd.GeoDataFrame:
    return polygons_to_points(g) if points_only else g

def _ensure_min_cols_points(g: gpd.GeoDataFrame, source_label: str) -> gpd.GeoDataFrame:
    if g.empty:
        return gpd.GeoDataFrame(columns=["niv3","niv2","niv1","source","geometry"], geometry="geometry", crs="EPSG:2154")

    g = safe_to_crs(g, 2154)
    g = ensure_niv_columns(g)
    g["source"] = source_label
    code_col = None
    for c in ("EUNIS_CODE","code_EUNIS","eunis_map","EUNIS_c"):
        if c in g.columns: code_col = c; break
    keep = ["niv3","niv2","niv1","source", g.geometry.name] + ([code_col] if code_col else [])

    if "EUNIS_CODE" not in g.columns:
        if "code_EUNIS" in g.columns:
            g["EUNIS_CODE"] = g["code_EUNIS"]
        elif "EUNIS_c" in g.columns:
            g["EUNIS_CODE"] = g["EUNIS_c"]

    if "EUNIS_CODE" in g.columns and "EUNIS_CODE" not in keep:
        keep.append("EUNIS_CODE")

    # Préserver les colonnes natives CLC (INPe)
    for extra in ("clc_ramsar_primary", "_clc_native"):
        if extra in g.columns and extra not in keep:
            keep.append(extra)

    return g[[c for c in keep if c in g.columns]]

def unify_points_sources(sources: dict[str, gpd.GeoDataFrame]) -> gpd.GeoDataFrame:
    parts = []
    for label, g in sources.items():
        if g is None or g.empty:
            continue
        parts.append(_ensure_min_cols_points(g, label))
    if not parts:
        return gpd.GeoDataFrame(columns=["niv3","niv2","niv1","source","geometry"], geometry="geometry", crs="EPSG:2154")
    out = pd.concat(parts, ignore_index=True)
    out["geom_id"] = _make_geom_id(out)
    # Inclure clc_ramsar_primary dans le dédoublonnage pour les sources
    # sans niv3 (ex. INPe dont niv3="")
    out["_clc_for_dedup"] = out["clc_ramsar_primary"].fillna("") if "clc_ramsar_primary" in out.columns else ""
    out = out.drop_duplicates(subset=["source", "niv3", "_clc_for_dedup", "geom_id"])
    out = out.drop(columns=["_clc_for_dedup"])
    return gpd.GeoDataFrame(out, geometry="geometry", crs="EPSG:2154")

def export_unified_points_by_tile(
    tiles: gpd.GeoDataFrame,
    unified_points: gpd.GeoDataFrame,
    out_dir: Path,
    prefix: str = "points_unifies",
    manifest_per_source: bool = True,
    multilabel_strategy: str = "majority",
) -> None:
    """
    Export unifié anti-doublons :
      1) résout multi-label au sein d'une même source (même point)
      2) assigne à une tuile unique (anti-chevauchement)
      3) export par groupby(tile_id_assigned)
    """
    if tiles is None or tiles.empty or unified_points is None or unified_points.empty:
        logging.warning("Rien à exporter : tiles.empty=%s, points.empty=%s",
                        getattr(tiles, "empty", True), getattr(unified_points, "empty", True))
        return

    tiles = safe_to_crs(tiles, 2154)
    pts = safe_to_crs(unified_points, 2154)

    # tuile unique
    pts = assign_unique_tile(pts, tiles)

    base_keep = [c for c in ("niv3", "niv2", "niv1", "source", "clc_ramsar_primary") if c in pts.columns]
    pts2 = pts[base_keep + ["tile_id_assigned", pts.geometry.name]].copy()

    for c in base_keep + ["tile_id_assigned"]:
        if c in pts2.columns:
            pts2[c] = pts2[c].astype("string").fillna("").astype(str)

    for tile_id, grp in pts2.groupby("tile_id_assigned"):
        if not tile_id:
            continue

        out_path = out_dir / f"{prefix}_tile-{tile_id}.gpkg"
        ensure_dir(out_path)

        g_out = gpd.GeoDataFrame(
            grp.drop(columns=["tile_id_assigned"]),
            geometry=pts.geometry.name,
            crs=pts.crs
        )
        g_out.to_file(out_path, driver="GPKG")
        logging.info("Export unifié -> %s (%d)", out_path.name, len(g_out))

        if manifest_per_source and "source" in g_out.columns:
            vc = g_out["source"].value_counts()
            for src, n in vc.items():
                append_manifest(out_dir, typ=str(src), tile_id=str(tile_id), path=out_path, n=int(n))
        else:
            append_manifest(out_dir, typ=prefix, tile_id=str(tile_id), path=out_path, n=len(g_out))

def lecture_pts_from_catalog(items: list[dict]) -> gpd.GeoDataFrame:
    parts = []
    for it in items:
        src = it["path"]
        p = Path(src)
        files = list(p.rglob("*.shp")) + list(p.rglob("*.gpkg")) if p.is_dir() else ([p] if p.exists() else [])

        logging.info("Scan %s", p)
        logging.info("Trouvé %d fichier(s)", len(files))

        if not files: logging.warning("Source introuvable: %s", p)
        for f in files:
            try:
                g = read_vector(f); g = safe_to_crs(g, 2154)

                if "EUNIS_c" in g.columns and "EUNIS_2022" not in g.columns:
                    g["EUNIS_2022"] = g["EUNIS_c"]

                g = _filter_by_year(g, it.get("min_year"), it.get("max_year"), it.get("date_col"))
                parts.append(g)
            except Exception as e:
                logging.warning("Lecture impossible %s : %s", f, e)
    if not parts:
        logging.error("Aucune donnée trouvée."); return gpd.GeoDataFrame(geometry=[], crs="EPSG:2154")
    g = pd.concat(parts, ignore_index=True)
    return gpd.GeoDataFrame(g, geometry=g.geometry, crs="EPSG:2154")

def _norm_series(s: pd.Series) -> pd.Series:
    s = s.astype("string").fillna("").str.strip().str.lower()
    s = s.apply(lambda x: unicodedata.normalize("NFKD", x).encode("ascii", "ignore").decode("ascii"))
    s = s.str.replace(r"\s+", " ", regex=True)
    s = s.str.replace(r"[-–—]", "-", regex=True)
    s = s.str.replace(r"[^\w\s\.-/]", "", regex=True)
    return s

def _first_present(df: pd.DataFrame, candidates: list[str]) -> Optional[str]:
    low = {c.lower(): c for c in df.columns}
    for c in candidates:
        if c.lower() in low:
            return low[c.lower()]
    return None

def stratified_keep_minority(
    g: "pd.DataFrame",
    by: str,
    frac_major: float,
    min_count_keep_all: int = 50,
    always_keep: "set[str] | None" = None,
    random_state: int = 42
) -> "pd.DataFrame":
    """
    always_keep : classes (valeurs de la colonne `by`) à conserver à 100%
    quel que soit leur effectif, en plus de celles sous min_count_keep_all.
    Permet de figer par catalogue des classes jugées prioritaires même si
    elles sont assez nombreuses pour être normalement sous-échantillonnées.
    """
    s = g[by].astype("string").fillna("").str.strip()
    counts = s.value_counts()
    always_keep = always_keep or set()

    major = counts[(counts > min_count_keep_all) & (~counts.index.isin(always_keep))].index

    if always_keep:
        n_always = int(s.isin(always_keep).sum())
        logging.info(
            "stratified_keep_minority: %d classes forcées à 100%% via always_keep "
            "(%d lignes concernées) : %s",
            len(always_keep & set(counts.index)), n_always, sorted(always_keep)
        )

    g_major = (
        g[s.isin(major)]
        .groupby(s[s.isin(major)], group_keys=False)
        .apply(lambda df: df.sample(frac=frac_major, random_state=random_state))
    )
    g_minor = g[~s.isin(major)]
    return pd.concat([g_major, g_minor], ignore_index=True)


def compute_min_frac_rpg(
    rpg_mapped: "gpd.GeoDataFrame",
    min_samples: int = 100,
    niv_col: str = "niv3",
    safety_factor: float = 1.5,
    min_count_keep_all: int = 0,
    always_keep: "set[str] | None" = None,
) -> float:
    """
    Calcule la fraction minimale du RPG nécessaire pour que chaque classe
    niv_col "majoritaire" (effectif > min_count_keep_all, ET pas dans
    always_keep) atteigne min_samples observations après tirage.

    min_count_keep_all / always_keep : classes déjà protégées à 100% par
    stratified_keep_minority (cf. appel en aval) -- exclues de ce calcul,
    sinon une classe protégée par ailleurs (ex. 141 obs, sous le seuil
    min_samples*safety_factor mais au-dessus de min_count_keep_all) pousse
    quand même frac_auto à 1.0 alors qu'elle sera gardée intégralement de
    toute façon dès lors qu'elle est listée dans always_keep.

    Retourne min(1.0, frac_calculée * safety_factor).
    """
    vc = (
        rpg_mapped[niv_col]
        .astype("string").replace("", pd.NA).dropna()
        .value_counts()
    )
    if vc.empty:
        logging.warning("compute_min_frac_rpg: aucune classe niv3 — frac=1.0 par défaut.")
        return 1.0

    always_keep = always_keep or set()
    vc_majoritaires = vc[(vc > min_count_keep_all) & (~vc.index.isin(always_keep))]
    if vc_majoritaires.empty:
        logging.info(
            "compute_min_frac_rpg: toutes les classes sont sous le seuil "
            "min_count_keep_all=%d ou dans always_keep (déjà protégées à 100%%) "
            "-- frac=1.0 par défaut (aucune classe majoritaire à sous-échantillonner).",
            min_count_keep_all
        )
        return 1.0

    rarest_class = vc_majoritaires.idxmin()
    rarest_count = int(vc_majoritaires.min())
    frac_needed = (min_samples * safety_factor) / rarest_count

    logging.info(
        "RPG frac auto: classe majoritaire la plus rare (> %d obs) = %s (%d obs) | "
        "min_samples=%d | safety=%.1f | frac calculée = %.4f",
        min_count_keep_all, rarest_class, rarest_count, min_samples, safety_factor,
        min(1.0, frac_needed)
    )
    return min(1.0, frac_needed)


def load_rpg_eunis_mapping_from_excel(excel_path: str | Path, use_actif_filter: bool = True) -> pd.DataFrame:
    """
    Mapping PatriNat pour RPG.

    Note thématique (crosswalk RPG_EUNIS_crosswalk.xlsx, feuille REF_CULTURES_GROUPES_CULTURES_2) :
      - ACTIF=oui retient 108 entrées sur 372 ; les cultures intensives non actives (maïs, etc.)
        sont donc déjà écartées, ce qui est écologiquement justifié.
      - Parmi les actifs, les codes EUNIS pertinents pour les milieux humides/naturels sont :
          D5.1 (roselière), E2.6 (prairies temporaires), J5.1 (marais salants).
      - H5.6 (parc d'élevage dégradé) est inclus car ACTIF=oui dans le crosswalk ;
        à surveiller selon le contexte régional (faible valeur patrimoniale).
      - I1.2 ? (code ambigu avec '?') est nettoyé par clean_to_valid_eunis_niv3 en aval
        (le '?' rend le code invalide → lignes supprimées naturellement).
      - 33 lignes actives sans code EUNIS (prairies permanentes non typées, plantes
        fourragères rares) sont écartées par drop_non_attribue dans apply_eunis_mapping_to_rpg.
    """
    excel_path = Path(excel_path)
    df = pd.read_excel(excel_path, sheet_name="REF_CULTURES_GROUPES_CULTURES_2")

    col_code_cult = _first_present(df, ["CODE_CULTURE", "CODECULTU", "CODE_CULTU", "CODE_CULT"])
    col_libelle   = _first_present(df, ["LIBELLE_CULTURE", "LIBELLE", "libelle_culture", "LIBELLE GROUPE CULTURE"])
    col_actif     = _first_present(df, ["ACTIF"])

    col_eunis_g3  = _first_present(
        df,
        ["EUNISG3²", "EUNIS3G²", "EUNIS3G2", "EUNIS G3²", "EUNIS_G3_2", "EUNIS3G", "EUNIS G3", "EUNIS_G3"]
    )

    if use_actif_filter and col_actif:
        df = df[df[col_actif].astype("string").str.strip().str.lower() == "oui"].copy()

    if not col_eunis_g3:
        raise KeyError(
            "Aucune colonne EUNISG3²/EUNIS3G²/EUNIS3G2 (niv3) trouvée dans la feuille de mapping."
        )

    out = pd.DataFrame({
        "code_culture":   (df[col_code_cult].astype("string").str.strip().str.lower() if col_code_cult else ""),
        "libelle_culture": df[col_libelle].astype("string") if col_libelle else "",
        "_libelle_norm":   _norm_series(df[col_libelle]) if col_libelle else "",
        "eunis_niv3":      df[col_eunis_g3].astype("string").fillna("").str.strip()
    })

    out = out[out["eunis_niv3"] != ""].copy()

    for key in ("_libelle_norm", "code_culture"):
        if key in out.columns and (out[key] != "").any():
            out = out.sort_values(by=[key]).drop_duplicates(subset=[key], keep="first")

    return out

def apply_eunis_mapping_to_rpg(
    rpg_gdf: gpd.GeoDataFrame,
    mapping_df: pd.DataFrame,
    prefer_continental: bool = True,
    exclude_vignes_vergers: bool = True,
    drop_non_attribue: bool = True,
    exclude_anecdotique: bool = False
) -> gpd.GeoDataFrame:
    g = rpg_gdf.copy()

    col_code_cult = _first_present(g, ["CODE_CULTURE","CODECULTU","CODE_CULTU","CODE_CULT"])
    col_libelle   = _first_present(g, ["LIBELLE_CULTURE","LIBELLE","libelle_culture","culture_d1","culture_d2","CULTURE","LIBELLE GROUPE CULTURE"])

    g["_code_culture_norm"] = g[col_code_cult].astype("string").str.strip().str.lower() if col_code_cult else ""
    g["_libelle_norm"]      = _norm_series(g[col_libelle]) if col_libelle else ""

    need = {"eunis_niv3"}
    if not need.issubset(set(mapping_df.columns)):
        raise ValueError(f"Mapping incomplet: attend {need}, trouvé {set(mapping_df.columns)}")

    merged = g.copy()
    merged["EUNIS_CODE"] = ""
    merged["EUNIS_SRC"]  = "none"

    if "_libelle_norm" in mapping_df.columns:
        left = merged[["_libelle_norm"]]
        fill = left.merge(mapping_df[["_libelle_norm","eunis_niv3"]], on="_libelle_norm", how="left")
        m = (merged["EUNIS_CODE"] == "") & fill["eunis_niv3"].notna()
        merged.loc[m, "EUNIS_CODE"] = fill.loc[m, "eunis_niv3"].astype("string")
        merged.loc[m, "EUNIS_SRC"]  = "libelle"

    if "code_culture" in mapping_df.columns and col_code_cult:
        left = merged[["_code_culture_norm"]]
        fill = left.merge(mapping_df[["code_culture","eunis_niv3"]],
                          left_on="_code_culture_norm", right_on="code_culture", how="left")
        m = (merged["EUNIS_CODE"] == "") & fill["eunis_niv3"].notna()
        merged.loc[m, "EUNIS_CODE"] = fill.loc[m, "eunis_niv3"].astype("string")
        merged.loc[m, "EUNIS_SRC"]  = "code_culture"

    def _choose_one(s: str) -> str:
        if not s: return ""
        parts = [t.split("(")[0].strip() for t in str(s).replace("/", ",").split(",") if t.strip()]
        if not parts: return ""
        if prefer_continental:
            nonA = [c for c in parts if not c.upper().startswith("A")]
            parts = nonA if nonA else parts
        return parts[0]

    merged["EUNIS_CODE"] = merged["EUNIS_CODE"].astype("string").map(_choose_one)

    before = len(merged)
    merged = merged[merged["EUNIS_CODE"] != ""].copy()
    logging.info("RPG: suppression des lignes sans correspondance -> %d → %d", before, len(merged))

    s = merged["EUNIS_CODE"].astype("string")
    merged["niv1"] = s.str.slice(0, 1)
    merged["niv2"] = s.str.extract(r"^([A-Z]\d)", expand=False).fillna("")
    merged["niv3"] = s.str.extract(r"^([A-Z]\d\.[A-Z0-9])", expand=False).fillna("")

    if exclude_vignes_vergers:
        b = len(merged)
        merged = merged[~merged["EUNIS_CODE"].str.contains(r"\bFB\.4\b|\bG1\.D\b", na=False)].copy()
        logging.info("RPG: exclusion FB.4 / G1.D -> %d → %d", b, len(merged))

    geom_name = g.geometry.name if isinstance(g, gpd.GeoDataFrame) else None
    merged = merged.drop(columns=[c for c in ["_code_culture_norm","_libelle_norm"] if c in merged.columns])
    if geom_name:
        merged = gpd.GeoDataFrame(merged, geometry=geom_name, crs=g.crs)
    return merged

def _read_bdtopo_veg_filtered(path: Path) -> gpd.GeoDataFrame:
    cols = ["cleabs","date_modification","nature","geometry"]
    try:
        import pyogrio
        g = pyogrio.read_dataframe(str(path), where="\"nature\" IN ('Vigne','Verger')")
    except Exception:
        g = gpd.read_file(str(path))
        g = g[g["nature"].isin(["Vigne","Verger"])][cols]
    return g

def _add_eunis_columns(df: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    df = df.copy()
    df["code_EUNIS"] = df["nature"].map({"Vigne":"FB.4","Verger":"G1.D"})
    df["niv3"] = df["code_EUNIS"].str[:4]; df["niv2"] = df["code_EUNIS"].str[:2]; df["niv1"] = df["code_EUNIS"].str[:1]
    return df

def merge_on_key(gleft: gpd.GeoDataFrame, right: pd.DataFrame, key: str = "id_station") -> gpd.GeoDataFrame:
    if key not in gleft.columns or key not in right.columns:
        logging.warning("Clé '%s' manquante pour la jointure — on renvoie la gauche telle quelle.", key)
        return gleft

    gl = gleft.copy()
    rr = right.copy()

    gl[key] = gl[key].astype("string").str.strip()
    rr[key] = rr[key].astype("string").str.strip()

    out = gl.merge(rr, on=key, how="inner")
    return gpd.GeoDataFrame(out, geometry=gl.geometry.name, crs=gl.crs)

_EUNIS_CODE_RE = re.compile(r"^[A-Z][A-Z0-9](?:\.[A-Z0-9])?$")

_EUNIS_CODE_LIST_SPLIT_RE = re.compile(r"[,\s/]+")

def _first_code(s: str) -> str:
    if not s: return ""
    s = s.strip().upper()
    s = _EUNIS_CODE_LIST_SPLIT_RE.split(s)[0]
    s = s.split("(")[0].strip()
    return s

def _derive_niv(code: str) -> tuple[str,str,str]:
    if not code:
        return ("","","")
    niv1 = code[0] if code[0].isalpha() else ""
    if "." in code:
        p = code.split(".", 1)
        niv2 = p[0]
        niv3 = f"{niv2}.{p[1][:1]}" if p[1] else ""
    else:
        niv2 = code
        niv3 = ""
    return (niv1, niv2, niv3)

def _is_valid_code(code: str) -> bool:
    if not code: return False
    if code.startswith("X"): return False
    return bool(_EUNIS_CODE_RE.match(code))

def clean_to_valid_eunis_niv3(
    df: pd.DataFrame,
    code_col: str,
    out_col: str = "EUNIS_CODE",
    dedupe_by_station: bool = False
    ) -> pd.DataFrame:
    if df is None or df.empty or code_col not in df.columns:
        return df

    BAD = ("NON ATTRIBUE", "NON ATTRIBUÉ", "EXOTIQUE", "JE NE SAIS PAS", "JE NE SAIS", "-", "—", "–", "NA", "N/A")

    g = df.copy()
    s = g[code_col].astype("string").fillna("").str.upper().str.strip()

    s = s.mask(s.str.startswith("X", na=False), "")
    for tok in BAD:
        s = s.mask(s.str.contains(tok, na=False), "")

    s_first = s.map(_first_code)

    def _force_niv3(code: str) -> str:
        if not code:
            return ""
        if "." in code:
            p = code.split(".", 1)
            return f"{p[0]}.{p[1][:1]}"
        return ""

    s_niv3 = s_first.map(_force_niv3)
    s_valid = s_niv3.where(s_niv3.map(_is_valid_code), "")

    g[out_col] = s_valid
    g = g[g[out_col] != ""].copy()

    n1, n2, n3 = zip(*g[out_col].map(_derive_niv))
    g["niv1"], g["niv2"], g["niv3"] = list(n1), list(n2), list(n3)

    if dedupe_by_station and "id_station" in g.columns:
        g["id_station"] = g["id_station"].astype("string")
        g = g.drop_duplicates(subset=["id_station", "niv3"])

    for c in (out_col, "niv1", "niv2", "niv3"):
        g[c] = g[c].astype(object)

    return g


def diag_multi_code_cells(
    df: pd.DataFrame,
    code_col: str,
    source_name: str = "",
    out_dir: "Path | None" = None,
) -> None:
    """
    Diagnostic (lecture seule, ne modifie rien) : détecte les lignes dont la
    cellule EUNIS contient PLUSIEURS codes (ex. "A1.1, A2.3" ou "A1.1/A2.3"),
    listés dans une seule cellule — pas à confondre avec le conflit multilabel
    (plusieurs LIGNES pour un même point). Dans ce cas, _first_code() ne garde
    silencieusement que le premier code ; les autres sont perdus sans trace.
    Ce diagnostic les rend visibles : rapport CSV (couples code_conservé /
    codes_perdus et leur fréquence) + export GPKG des lignes concernées pour
    inspection QGIS. Ne change RIEN au comportement actuel du pipeline.
    """
    if df is None or df.empty or code_col not in df.columns:
        return

    label = source_name or code_col
    s = df[code_col].astype("string").fillna("").str.strip()

    def _tokens(x: str) -> list[str]:
        if not x:
            return []
        return [t for t in _EUNIS_CODE_LIST_SPLIT_RE.split(x.upper()) if t]

    tokens = s.map(_tokens)
    n_tokens = tokens.map(len)
    multi_mask = n_tokens > 1
    n_affected = int(multi_mask.sum())

    if n_affected == 0:
        logging.info("[DIAG multi-code] %s: aucune cellule avec plusieurs codes détectée.", label)
        return

    kept = tokens[multi_mask].map(lambda L: L[0].split("(")[0].strip())
    discarded = tokens[multi_mask].map(lambda L: ",".join(L[1:]))

    logging.warning(
        "[DIAG multi-code] %s: %d lignes ont PLUSIEURS codes EUNIS dans une seule cellule "
        "(_first_code ne garde silencieusement que le premier — les autres sont actuellement "
        "perdus, sans aucune trace jusqu'ici). Exemples de cellules concernées: %s",
        label, n_affected, s[multi_mask].head(5).tolist()
    )

    if out_dir is None:
        return

    out_dir = Path(out_dir)
    summary = pd.DataFrame({
        "code_conserve": kept.values,
        "codes_perdus": discarded.values,
    })
    summary_counts = (
        summary.groupby(["code_conserve", "codes_perdus"]).size()
        .rename("n_lignes").reset_index()
        .sort_values("n_lignes", ascending=False)
    )
    out_csv = out_dir / f"diag_multicode_{source_name or 'source'}.csv"
    try:
        summary_counts.to_csv(out_csv, index=False)
        logging.info("[DIAG multi-code] %s: résumé écrit -> %s (%d combinaisons distinctes).",
                     label, out_csv, len(summary_counts))
    except Exception as e:
        logging.warning("[DIAG multi-code] %s: écriture CSV impossible: %s", label, e)

    if isinstance(df, gpd.GeoDataFrame) and df.geometry.name in df.columns:
        gdf_export = df.loc[multi_mask].copy()
        gdf_export["_code_complet"] = s[multi_mask].values
        gdf_export["_code_conserve"] = kept.values
        gdf_export["_codes_perdus"] = discarded.values
        out_gpkg = out_dir / f"points_multicode_{source_name or 'source'}.gpkg"
        try:
            gdf_export.to_file(out_gpkg, driver="GPKG")
            logging.info("[DIAG multi-code] %s: export GPKG écrit -> %s (%d lignes).",
                         label, out_gpkg, len(gdf_export))
        except Exception as e:
            logging.warning("[DIAG multi-code] %s: export GPKG impossible: %s", label, e)


def clean_to_valid_eunis_niv3_with_promotion(
    df: pd.DataFrame,
    code_col: str,
    out_col: str = "EUNIS_CODE",
    dedupe_by_station: bool = False,
    promote: bool = False,
    source_name: str = "",
    out_dir: "Path | None" = None,
) -> pd.DataFrame:
    """
    Variante de clean_to_valid_eunis_niv3 qui :
      1. Calcule TOUJOURS un diagnostic (avant tout filtrage) : combien de points
         n'ont qu'un code EUNIS niv2 (pas de niv3), et sur quelles classes niv2.
      2. Si promote=True, réintègre ces points avec niv3 := niv2 (comportement de
         l'ancienne fonction promote_niv2_to_niv3, jamais câblée dans le script
         original — cf. discussion).

    IMPORTANT — pourquoi ce n'est pas juste "appeler promote_niv2_to_niv3 après
    clean_to_valid_eunis_niv3" : clean_to_valid_eunis_niv3 met out_col à "" pour
    tout code sans point (niv2 seul), PUIS filtre les lignes où out_col == "".
    Les lignes niv2-seules n'existent donc déjà plus quand niv1/niv2/niv3 sont
    construites. La promotion doit capturer ces lignes AVANT ce filtrage, sur
    le code brut — c'est ce que fait cette fonction.
    """
    if df is None or df.empty or code_col not in df.columns:
        return clean_to_valid_eunis_niv3(df, code_col, out_col, dedupe_by_station)

    # --- 1. Diagnostic, sur le code brut, avant tout filtrage/dropna ---
    s = df[code_col].astype("string").fillna("").str.upper().str.strip()
    s = s.mask(s.str.startswith("X", na=False), "")
    s_first = s.map(_first_code)
    has_dot = s_first.str.contains(r"\.", regex=True, na=False)
    niv2_only_mask = (s_first != "") & (~has_dot) & s_first.map(_is_valid_code)

    n_affected = int(niv2_only_mask.sum())
    label = source_name or code_col
    if n_affected > 0:
        counts = s_first[niv2_only_mask].value_counts()
        logging.info(
            "[DIAG niv2->niv3] %s: %d points avec un code niv2 seul (pas de niv3 renseigné), "
            "sur %d classes niv2 concernées.",
            label, n_affected, int(counts.shape[0])
        )
        logging.info("[DIAG niv2->niv3] %s: détail par classe niv2 :\n%s", label, counts.to_string())
        if out_dir is not None:
            out_csv = Path(out_dir) / f"diag_niv2_sans_niv3_{source_name or 'source'}.csv"
            counts.rename("n_points").rename_axis("niv2_code").reset_index().to_csv(out_csv, index=False)
    else:
        logging.info("[DIAG niv2->niv3] %s: aucun point niv2-seul détecté.", label)

    # --- 2. Nettoyage normal (comportement inchangé pour les codes déjà niv3) ---
    g_niv3 = clean_to_valid_eunis_niv3(df, code_col=code_col, out_col=out_col,
                                        dedupe_by_station=dedupe_by_station)

    if not promote or n_affected == 0:
        return g_niv3

    # --- 3. Promotion niv2 -> niv3 (réintégration des points sinon perdus) ---
    codes = s_first[niv2_only_mask]
    g_niv2 = df.loc[niv2_only_mask].copy()
    g_niv2[out_col] = codes
    g_niv2["niv1"] = codes.str[0]
    g_niv2["niv2"] = codes
    g_niv2["niv3"] = codes  # <- la promotion elle-même : niv3 := niv2

    if dedupe_by_station and "id_station" in g_niv2.columns:
        g_niv2["id_station"] = g_niv2["id_station"].astype("string")
        g_niv2 = g_niv2.drop_duplicates(subset=["id_station", "niv3"])

    for c in (out_col, "niv1", "niv2", "niv3"):
        g_niv2[c] = g_niv2[c].astype(object)

    logging.info(
        "[PROMOTE niv2->niv3] %s: %d points promus et réintégrés (niv3 := niv2). "
        "ATTENTION : ces points seront comptés dans des classes niv2 (ex. 'A1'), "
        "qui n'existent pas forcément dans le crosswalk EUNIS->CLC-Ramsar (indexé "
        "sur des codes niv3 réels, ex. 'A1.1') — ils risquent de rester sans "
        "clc_ramsar_primary à l'étape 2, sauf si le crosswalk prévoit une entrée "
        "pour le code niv2 lui-même.",
        label, len(g_niv2)
    )

    return pd.concat([g_niv3, g_niv2], ignore_index=False)


def _normalize_first_full_code(s: pd.Series) -> pd.Series:
    ss = s.astype("string").fillna("").str.upper().str.strip()
    ss = ss.str.replace(r"[,\s/]+", ",", regex=True).str.split(",", expand=False).map(lambda L: (L[0] if L else ""))
    ss = ss.str.split("(", n=1, expand=True).iloc[:,0].str.strip()
    return ss

def filter_classes_with_report(
    gdf: gpd.GeoDataFrame,
    out_dir: Path,
    label_col: str = "niv3",
    filter_mode: str = "manual",
    min_samples: int = 50,
    filter_quantile: float = 0.25,
    report_filename: str = "filter_report_unified.csv",
    log_label: str = "",
    always_keep: "set[str] | None" = None,
) -> gpd.GeoDataFrame:
    """
    always_keep : classes (valeurs de label_col) jamais retirées, quel que
    soit leur effectif -- même principe que stratified_keep_minority (cf.
    RPG). Ne recalcule rien : une classe listée ici survit au filtre par
    décision (ex. décision d'Anis sur une classe jugée essentielle malgré un
    effectif national insuffisant), pas parce qu'un nouvel apport de points
    l'aurait fait repasser le seuil.
    """
    if gdf is None or gdf.empty or label_col not in gdf.columns:
        logging.warning("[FILTER] colonne '%s' absente ou gdf vide → skip.", label_col)
        return gdf

    always_keep = {str(c).strip() for c in (always_keep or set())}

    s = gdf[label_col].astype("string").fillna("").str.strip()
    counts = s.replace("", pd.NA).dropna().value_counts().sort_index()

    if filter_mode == "quantile":
        threshold = int(np.percentile(counts.values, filter_quantile * 100))
        method_label = f"quantile_{filter_quantile}"
    else:
        threshold = int(min_samples)
        method_label = "manual"

    logging.info(
        "[FILTER] %s | col=%s | mode=%s | seuil=%d | classes=%d",
        log_label or "-", label_col, method_label, threshold, len(counts)
    )

    report_rows = []
    for classe, effectif in counts.items():
        force_garde = str(classe).strip() in always_keep
        if effectif >= threshold:
            statut = "KEPT"
        elif force_garde:
            statut = "KEPT_FORCE_ALWAYS_KEEP"
        else:
            statut = "DROPPED"
        report_rows.append({
            "classe": classe,
            "effectif": int(effectif),
            "seuil": threshold,
            "methode": method_label,
            "label_col": label_col,
            "statut": statut,
            "force_always_keep": force_garde,
        })

    report_df = pd.DataFrame(report_rows).sort_values("effectif", ascending=False)
    report_path = out_dir / report_filename
    report_df.to_csv(report_path, index=False, encoding="utf-8")
    logging.info("[FILTER] rapport écrit : %s", report_path)

    n_dropped_classes = (report_df["statut"] == "DROPPED").sum()
    dropped_list = report_df.loc[report_df["statut"] == "DROPPED", "classe"].tolist()
    logging.info(
        "[FILTER] %d classes supprimées (n<%d) : %s",
        n_dropped_classes, threshold,
        ", ".join(str(c) for c in dropped_list[:15]) + ("..." if n_dropped_classes > 15 else "")
    )

    forced = report_df[report_df["statut"] == "KEPT_FORCE_ALWAYS_KEEP"]
    if not forced.empty:
        logging.warning(
            "[FILTER] %d classe(s) conservée(s) malgré un effectif sous le seuil "
            "(always_keep) : %s",
            len(forced),
            ", ".join(f"{r.classe} ({r.effectif} pts, seuil {r.seuil})" for r in forced.itertuples())
        )

    small = set(dropped_list)| {""}   # retire aussi les points à label vide
                                     # (codes EUNIS exclus du crosswalk, ex. 141)
    n0 = len(gdf)
    out = gdf[~s.isin(small)].copy()
    logging.info("[FILTER] %d → %d points (%d supprimés).", n0, len(out), n0 - len(out))
    return out

def summarize_niv3_with_components(
    df: pd.DataFrame,
    src_name: str,
    out_dir: Path,
    code_col: str = "EUNIS_CODE",
    filename: str | None = None
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)

    if df is None or getattr(df, "empty", True) or code_col not in df.columns:
        logging.warning("[%s] summarize_niv3_with_components: rien à écrire (df vide ou %s absent).", src_name, code_col)
        return

    full = _normalize_first_full_code(df[code_col])
    def _to_niv3(code: str) -> str:
        if not code: return ""
        if "." in code:
            p = code.split(".", 1)
            return f"{p[0]}.{p[1][:1]}" if p[1] else ""
        return ""
    niv3 = full.map(_to_niv3)

    tab = pd.DataFrame({"_full": full, "niv3": niv3})
    tab = tab[tab["niv3"] != ""].copy()

    if tab.empty:
        logging.warning("[%s] summarize_niv3_with_components: aucune valeur niv3 exploitable.", src_name)
        return

    grp = tab.groupby("niv3")["_full"]
    n_points = grp.size().rename("n_points")
    components = grp.apply(lambda s: ",".join(sorted(set(s)))).rename("components")

    def _with_counts(s: pd.Series) -> str:
        vc = s.value_counts()
        return ", ".join([f"{k}:{int(v)}" for k, v in vc.items()])
    components_with_counts = grp.apply(_with_counts).rename("components_with_counts")

    rep = pd.concat([n_points, components, components_with_counts], axis=1).reset_index()

    fname = filename or f"report_eunis_ALL_{src_name}.csv"
    out_path = out_dir / fname
    rep.to_csv(out_path, index=False, encoding="utf-8")
    logging.info("[%s] Rapport ALL (niv3 + composants) écrit: %s (%d lignes)", src_name, out_path.name, len(rep))
