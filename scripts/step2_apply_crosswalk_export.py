# -*- coding: utf-8 -*-
"""
ÉTAPE 2 — Intégration INPe, application du crosswalk CLC-Ramsar, export final
================================================================================

Prend en entrée la sortie de step1_harmonize_sources.py
(unified_niv3_pre_crosswalk.parquet) et :

    1. Charge l'INPe (SEULE source à intervenir ici, cf. discussion :
       elle attribue clc_ramsar_primary nativement, jamais via EUNIS)
    2. Fusionne avec le jeu EUNIS niv3 issu de l'étape 1
    3. Applique le crosswalk EUNIS -> CLC-Ramsar (fichier produit par
       step3_build_crosswalk.py, ou tout fichier au même format)
    4. Restaure les codes CLC-Ramsar natifs pour les points sans niv3 (INPe)
    5. Filtre les classes minoritaires (sur niv3 OU clc_ramsar_primary)
    6. Produit les graphes de fréquence (niv3 EUNIS + clc_ramsar_primary)
    7. Assigne les tuiles et exporte le jeu final par tuile (GPKG)

Ce script est celui qu'on relance à chaque nouvelle donnée ajoutée
(nouvelle CBN, nouveau RPG, etc.) — PAS besoin de repasser par
step3_build_crosswalk.py à chaque fois, seulement si de nouvelles données
créent ou repeuplent significativement des codes EUNIS ambigus (cf. discussion).

USAGE :
    python step2_apply_crosswalk_export.py --wd /path/to/ech_de_ref \
        --in-dir outputs_ech_de_ref_2026-08-19 \
        --out-dir outputs_ech_de_ref_2026-08-19
"""

from __future__ import annotations
import sys
import logging
import argparse
from pathlib import Path

LIB_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LIB_DIR))

from cartoMH_ref_lib import (  # noqa: E402
    setup_logging,
    load_catalog_xlsx,
    resolve_out_dir,
    read_tiles_from_catalog,
    load_inpe_clc_native,
    load_eunis2012_to_clc_ramsar_mapping,
    apply_eunis2012_to_clc_ramsar,
    filter_classes_with_report,
    plot_top_niv3_freq,
    export_unified_points_by_tile,
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Étape 2 — INPe + crosswalk CLC-Ramsar + export final.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--wd", required=True,
                   help="Répertoire de travail (contenant ech_de_ref_catalog_centralise.xlsx)")
    p.add_argument("--in-dir", required=True,
                   help="Dossier de sortie de step1 (contient unified_niv3_pre_crosswalk.parquet)")
    p.add_argument("--out-dir", default=None,
                   help="Dossier de sortie de cette étape (défaut: identique à --in-dir)")
    p.add_argument("--no-inpe", action="store_true", help="Ne pas intégrer l'INPe")
    p.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    return p


def main() -> None:
    args = build_parser().parse_args()
    setup_logging(level=args.log_level)

    base = Path(args.wd).resolve()
    if not base.exists():
        logging.error("WD introuvable : %s", base)
        raise SystemExit(2)

    catalog_path = base / "ech_de_ref_catalog_centralise.xlsx"
    try:
        cat = load_catalog_xlsx(catalog_path, base)
    except FileNotFoundError as e:
        logging.error(str(e))
        raise SystemExit(4)

    in_dir = Path(args.in_dir)
    if not in_dir.is_absolute():
        in_dir = base / in_dir
    out_dir = resolve_out_dir(base, args.out_dir) if args.out_dir else in_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        fh = logging.FileHandler(out_dir / "run_step2.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%H:%M:%S"))
        logging.getLogger().addHandler(fh)
    except Exception as e:
        logging.warning("Impossible d'ajouter le fichier log: %s", e)

    import pandas as pd
    import geopandas as gpd

    # --- 1. Charger la sortie de l'étape 1 ---
    in_parquet = in_dir / "unified_niv3_pre_crosswalk.parquet"
    if not in_parquet.exists():
        logging.error("Fichier introuvable : %s (as-tu lancé step1_harmonize_sources.py ?)", in_parquet)
        raise SystemExit(3)
    unified = gpd.read_parquet(in_parquet)
    logging.info("Jeu EUNIS niv3 chargé depuis l'étape 1 : %d points", len(unified))

    if "clc_ramsar_primary" not in unified.columns:
        unified["clc_ramsar_primary"] = ""
    unified["_clc_native"] = ""  # sert à la restauration native ci-dessous

    # --- 2. INPe (seule source intégrée ici, cf. discussion) ---
    if not args.no_inpe:
        inpe_path = cat.get("inpe_path")
        if not inpe_path:
            logging.warning("INPe: chemin non défini dans le catalogue (type=inpe) — ignoré.")
        else:
            try:
                points_only = bool(cat["run"]["points_only"])
                gdf_inpe = load_inpe_clc_native(inpe_path, points_only=points_only)
                if gdf_inpe is not None and not gdf_inpe.empty:
                    logging.info(
                        "INPe: %d points chargés | classes: %s",
                        len(gdf_inpe), gdf_inpe["clc_ramsar_primary"].value_counts().to_dict()
                    )
                    # Colonnes manquantes pour l'alignement avec 'unified'
                    for c in ("niv1", "niv2", "niv3", "EUNIS_CODE"):
                        if c not in gdf_inpe.columns:
                            gdf_inpe[c] = ""
                    gdf_inpe["_clc_native"] = gdf_inpe["clc_ramsar_primary"]

                    common_cols = [c for c in unified.columns if c in gdf_inpe.columns]
                    unified = gpd.GeoDataFrame(
                        pd.concat([unified[common_cols], gdf_inpe[common_cols]], ignore_index=True),
                        geometry=unified.geometry.name if unified.geometry.name in common_cols else "geometry",
                        crs=unified.crs,
                    )
                else:
                    logging.warning("INPe: aucune entité exploitable.")
            except Exception as e:
                logging.exception("INPe: chargement échoué : %s", e)

    # --- 3. Application du crosswalk EUNIS -> CLC-Ramsar ---
    clc_applied = False
    map_path = cat.get("eunis_to_clc_ramsar_path")
    if map_path:
        try:
            m_clc = load_eunis2012_to_clc_ramsar_mapping(map_path)
            unified = apply_eunis2012_to_clc_ramsar(unified, m_clc, eunis_niv3_col="niv3", out_col="clc_ramsar_primary")
            clc_applied = True
            logging.info("CLC-Ramsar: conversion appliquée.")
        except Exception as e:
            logging.warning("CLC-Ramsar: conversion non appliquée: %s", e)
    else:
        logging.warning("CLC-Ramsar: pas de 'eunis_to_clc_ramsar' dans le catalogue -> skip.")

    # --- 4. Restauration des codes natifs (INPe) écrasés par l'étape 3 ---
    if "clc_ramsar_primary" in unified.columns and "_clc_native" in unified.columns:
        native_mask = (
            unified["_clc_native"].astype("string").fillna("") != ""
        ) & (
            unified["clc_ramsar_primary"].astype("string").fillna("") == ""
        )
        unified.loc[native_mask, "clc_ramsar_primary"] = unified.loc[native_mask, "_clc_native"]
        unified = unified.drop(columns=["_clc_native"])

    # --- 5. Filtre classes minoritaires ---
    min_n = int(cat["run"].get("min_samples_niv3", 50))
    filter_mode_niv3 = cat["run"].get("filter_mode_niv3", "manual")
    filter_quantile_niv3 = float(cat["run"].get("filter_quantile_niv3", 0.25))
    label_col_filter = cat["run"].get("label_col_filter", "niv3")

    effective_label_col = label_col_filter
    if effective_label_col == "clc_ramsar_primary" and not clc_applied:
        logging.warning("[FILTER] repli sur 'niv3' (crosswalk non appliqué).")
        effective_label_col = "niv3"

    unified = filter_classes_with_report(
        unified, out_dir=out_dir, label_col=effective_label_col,
        filter_mode=filter_mode_niv3, min_samples=min_n,
        filter_quantile=filter_quantile_niv3,
        report_filename="filter_report_unified.csv", log_label="unified",
    )

    # --- 6. Graphes de fréquence ---
    topn = int(cat["run"].get("eunis_top_n", 20))
    plot_top_niv3_freq(unified, out_dir, top_n=topn, fname="freq_niv3_eunis_top20.png",
                        label_col="niv3", ylabel_title="Classe EUNIS niv3")
    if clc_applied and "clc_ramsar_primary" in unified.columns:
        has_clc = unified["clc_ramsar_primary"].astype("string").replace("", pd.NA).notna().any()
        if has_clc:
            plot_top_niv3_freq(unified, out_dir, top_n=topn, fname="freq_clc_ramsar_top20.png",
                                label_col="clc_ramsar_primary", ylabel_title="Classe CLC-Ramsar")
        else:
            logging.warning("Graphe CLC-Ramsar non généré : colonne vide après conversion.")

    # --- 7. Assignation des tuiles + export final ---
    tiles = read_tiles_from_catalog(cat)
    export_unified_points_by_tile(
        tiles, unified, out_dir, prefix="points_unifies", multilabel_strategy="majority",
    )

    logging.info("=== FIN ÉTAPE 2 === %d points exportés, colonnes: %s", len(unified), list(unified.columns))


if __name__ == "__main__":
    main()

# Exemple d'appel Spyder (runfile) — adapter le chemin de travail local :
# runfile('<chemin_local>/scripts/step2_apply_crosswalk_export.py',
#         args='--wd <chemin_local>/ech_de_ref --in-dir <chemin_local>/ech_de_ref/WORK/output_ech_de_ref_v20260820')
