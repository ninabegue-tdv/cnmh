# -*- coding: utf-8 -*-
"""
ÉTAPE 3 (intermédiaire) — Construction / révision du crosswalk EUNIS -> CLC-Ramsar
======================================================================================

À exécuter :
    - une première fois, pour construire le crosswalk initial ;
    - à nouveau UNIQUEMENT si :
        a) le fichier source brut (Wetlands_and_Classification_System_crosswalks)
           est mis à jour, OU
        b) de nouvelles données font apparaître ou repeupler significativement
           un code EUNIS ambigu qui ne l'était pas auparavant (à surveiller via
           la colonne modeled_n_points), OU
        c) une correction (overrides) est ajoutée/modifiée.

Ce script ne doit JAMAIS être suivi d'une édition manuelle du fichier de sortie.
Toute correction passe par --overrides (CSV), qui est fusionné programmatiquement
et reste comme trace écrite de la décision.

ENTRÉES :
    --raw-crosswalk   Fichier source brut (ex. Wetlands_and_Classification_
                       System_crosswalks_v0_1.xlsx), feuille "Nomenclatures_Crosswalk"
                       avec colonnes 'EUNIS 2012 Code', 'EUNIS 2012 Name',
                       'CLC-Ramsar Code'.
    --report          report_eunis_ALL_unified_BEFORE_MIN_SAMPLES.csv,
                       produit par step1_harmonize_sources.py (comptage des
                       points RÉELS par code EUNIS niv3 — indépendant du
                       crosswalk, cf. discussion : l'assignation EUNIS niv3
                       est terminée avant toute conversion CLC-Ramsar, donc ce
                       comptage n'a pas besoin d'un crosswalk pour exister).
    --overrides       CSV de corrections tracées (optionnel, créé vide si absent).
                       Colonnes : EUNIS_NIV3, clc_ramsar_primary_override,
                                  justification, auteur, date
    --group1-mapping  (optionnel) CSV à 2 colonnes clc_ramsar_primary, clc_ramsar_group1
                       si un regroupement est défini. Sinon la colonne est
                       laissée vide avec un avertissement (à dire d'expert,
                       cf. discussion — pas automatisé pour l'instant).

SORTIE :
    eunis_to_clc_ramsar_singlecode_for_modeled_<date>.xlsx
    Feuilles : crosswalk_updated, qa_modeled_ambiguous, overrides_applied

RÈGLE DE CHOIX PAR DÉFAUT (documentée, pas cachée) :
    Pour un code EUNIS ambigu SANS override, le candidat retenu est celui de
    plus petite valeur numérique parmi les codes CLC-Ramsar candidats. C'est
    un choix arbitraire et reproductible, PAS une décision écologique — il
    doit être traité comme un repli par défaut, à corriger via --overrides
    dès qu'un dire d'expert existe, en priorité sur les codes marqués
    is_modeled_in_report=True (cf. discussion sur le tri lexicographique
    hérité de l'ancien simplify_crosswalk.py, qui n'était pas motivé non plus).

USAGE :
    python step3_build_crosswalk.py \
        --raw-crosswalk Wetlands_and_Classification_System_crosswalks_v0_1.xlsx \
        --report outputs_ech_de_ref_2026-08-19/report_eunis_ALL_unified_BEFORE_MIN_SAMPLES.csv \
        --overrides overrides_crosswalk.csv \
        --out eunis_to_clc_ramsar_singlecode_for_modeled_2026-08-19.xlsx

Exemple d'appel via --config (adapter le chemin local) :
    runfile('<chemin_local>/scripts/step3_build_crosswalk.py',
            args='--config <chemin_local>/scripts/crosswalk_catalog.yaml')
"""

from __future__ import annotations
import argparse
import logging
import re
from datetime import date
from pathlib import Path

import pandas as pd
import openpyxl

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%H:%M:%S")

EUNIS_TOKEN_SPLIT = re.compile(r"[,\s/;]+")
EUNIS_ALLOWED = re.compile(r"[^A-Z0-9\.]")

OVERRIDES_COLUMNS = ["EUNIS_NIV3", "clc_ramsar_primary_override", "justification", "auteur", "date"]

# Valeur sentinelle pour un override "exclure ce code" -- distincte d'une
# cellule simplement vide, qui après lecture CSV (dtype=str) devient NaN et
# est alors INDISCERNABLE d'une absence totale d'override (cf. bug
# 2026-09-23 : I2.2 laissé vide dans overrides_crosswalk.csv pour signifier
# "exclure 141", mais .fillna(clc_ramsar_primary_default) retombait
# silencieusement sur le choix numérique par défaut -- 141 jamais exclu en
# pratique malgré l'override présent dans overrides_applied).
EXCLUDE_SENTINEL = "EXCLU"


def normalize_eunis_cell(val) -> list[str]:
    if val is None:
        return []
    s = str(val).strip().upper()
    if not s:
        return []
    s = s.split("(")[0].strip()
    tokens = [t for t in EUNIS_TOKEN_SPLIT.split(s) if t]
    out = []
    for t in tokens:
        t = EUNIS_ALLOWED.sub("", t)
        if t:
            out.append(t)
    return out


def is_eunis_niv3(code: str) -> bool:
    if not code or code.startswith("X") or "." not in code:
        return False
    a, b = code.split(".", 1)
    return bool(a) and bool(b[:1])


def force_to_niv3(code: str) -> str:
    if not is_eunis_niv3(code):
        return ""
    a, b = code.split(".", 1)
    return f"{a}.{b[:1]}"


def autodetect_col(df: pd.DataFrame, candidates: list[str]) -> str | None:
    low = {c.lower().strip(): c for c in df.columns}
    for k in candidates:
        if k.lower() in low:
            return low[k.lower()]
    return None

def read_csv_robust(path: Path, **kwargs) -> pd.DataFrame:
    """
    Lecture CSV tolérante aux exports Excel français : encodage Windows-1252
    (pas UTF-8) et séparateur point-virgule (pas virgule) sont la norme quand
    le fichier a été édité/enregistré via Excel en France. On tente UTF-8
    d'abord (cas où le fichier a été écrit par un script Python, comme le
    fichier vide généré par ce script la première fois), puis on retombe sur
    cp1252 si un caractère accentué fait planter le décodage. sep=None avec
    engine='python' détecte automatiquement virgule vs point-virgule.
    """
    try:
        return pd.read_csv(path, sep=None, engine="python", encoding="utf-8", **kwargs)
    except UnicodeDecodeError:
        logging.warning(
            "%s : échec de lecture en UTF-8 (probable export Excel en Windows-1252) "
            "-> nouvelle tentative en cp1252.", path
        )
        return pd.read_csv(path, sep=None, engine="python", encoding="cp1252", **kwargs)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Étape 3 — Construction reproductible du crosswalk EUNIS -> CLC-Ramsar.")
    p.add_argument("--config", type=Path, default=None,
                   help="crosswalk_catalog.yaml — fournit des valeurs par défaut pour les "
                        "options ci-dessous. Toute option passée explicitement en ligne de "
                        "commande a priorité sur le YAML.")
    p.add_argument("--raw-crosswalk", type=Path, default=None)
    p.add_argument("--raw-sheet", default=None, help="Nom ou index de la feuille (défaut: première feuille)")
    p.add_argument("--report", type=Path, default=None,
                   help="report_eunis_ALL_unified_BEFORE_MIN_SAMPLES.csv (issu de step1)")
    p.add_argument("--overrides", type=Path, default=None,
                   help="CSV de corrections tracées. Créé (vide, avec en-têtes) si absent.")
    p.add_argument("--group1-mapping", type=Path, default=None)
    p.add_argument("--out", type=Path, default=None,
                   help="Défaut: eunis_to_clc_ramsar_singlecode_for_modeled_<date>.xlsx")
    return p


def _load_yaml_config(path: Path) -> dict:
    try:
        import yaml
    except ImportError as e:
        raise ImportError(
            "Le paquet 'pyyaml' est requis pour --config. Installer avec : pip install pyyaml"
        ) from e
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def main() -> None:
    args = build_parser().parse_args()

    # --- Fusion YAML (--config) + arguments CLI, CLI prioritaire ---
    cfg = _load_yaml_config(args.config) if args.config else {}

    def _resolve(cli_val, yaml_key, cast=None, default=None):
        if cli_val is not None:
            return cli_val
        v = cfg.get(yaml_key, default)
        if v is None:
            return None
        return cast(v) if cast else v

    args.raw_crosswalk = _resolve(args.raw_crosswalk, "raw_crosswalk", cast=Path)
    args.raw_sheet = _resolve(args.raw_sheet, "raw_sheet", default=0)
    args.report = _resolve(args.report, "report", cast=Path)
    args.overrides = _resolve(args.overrides, "overrides", cast=Path)
    args.group1_mapping = _resolve(args.group1_mapping, "group1_mapping", cast=Path)
    args.out = _resolve(args.out, "out", cast=Path)

    if args.raw_crosswalk is None or args.report is None:
        raise SystemExit(
            "--raw-crosswalk et --report sont obligatoires (fournis directement "
            "ou via --config crosswalk_catalog.yaml)."
        )

    today = date.today().isoformat()
    out_path = args.out or Path(f"eunis_to_clc_ramsar_singlecode_for_modeled_{today}.xlsx")

    # --- 1. Lecture de la source brute + éclatement des codes EUNIS ---
    if not args.raw_crosswalk.exists():
        raise FileNotFoundError(args.raw_crosswalk)
    raw = pd.read_excel(args.raw_crosswalk, sheet_name=args.raw_sheet, dtype=str)

    col_eunis = autodetect_col(raw, ["EUNIS 2012 Code", "EUNIS_2012", "EUNIS", "EUNIS_CODE"])
    col_name = autodetect_col(raw, ["EUNIS 2012 Name", "EUNIS_2012_NAME", "EUNIS_NAME"])
    col_clc = autodetect_col(raw, ["CLC-Ramsar Code", "CLC_RAMSAR_CODE", "CLC_RAMSAR"])
    if not col_eunis or not col_clc:
        raise KeyError(f"Colonnes EUNIS/CLC-Ramsar non détectées. Colonnes dispo: {list(raw.columns)}")
    logging.info("Colonnes source: EUNIS=%s | NAME=%s | CLC-Ramsar=%s", col_eunis, col_name, col_clc)

    work = raw.copy()
    work["_eunis_list"] = work[col_eunis].map(normalize_eunis_cell)
    work = work.explode("_eunis_list", ignore_index=True)
    work["EUNIS_NIV3"] = work["_eunis_list"].astype("string").fillna("").str.strip().map(force_to_niv3)
    work = work[work["EUNIS_NIV3"] != ""].copy()
    work["CLC_RAMSAR_CODE"] = work[col_clc].astype("string").fillna("").str.strip()
    work = work[work["CLC_RAMSAR_CODE"] != ""].copy()
    work = work.drop_duplicates(subset=["EUNIS_NIV3", "CLC_RAMSAR_CODE"])

    name_map = {}
    if col_name:
        for _, row in work.iterrows():
            code = row["EUNIS_NIV3"]
            if code not in name_map and pd.notna(row.get(col_name)):
                name_map[code] = str(row[col_name]).strip()

    # --- 2. Statistiques d'ambiguïté (n_clc_ramsar, codes_original — SANS troncature) ---
    agg = (
        work.groupby("EUNIS_NIV3")["CLC_RAMSAR_CODE"]
        .agg(
            n_clc_ramsar="nunique",
            clc_ramsar_codes_original=lambda s: ", ".join(sorted(set(s), key=lambda x: (len(x), x))),
        )
        .reset_index()
    )
    agg["is_ambiguous"] = agg["n_clc_ramsar"] > 1
    agg["EUNIS_2012_NAME"] = agg["EUNIS_NIV3"].map(name_map).fillna("")

    logging.info("Codes EUNIS niv3 dans le crosswalk: %d | ambigus: %d",
                 agg.shape[0], int(agg["is_ambiguous"].sum()))

    # --- 3. Croisement avec les effectifs réels (rapport de l'étape 1) ---
    if not args.report.exists():
        raise FileNotFoundError(args.report)
    rep = pd.read_csv(args.report, dtype=str)
    low = {c.lower(): c for c in rep.columns}
    niv3_col = low.get("niv3") or low.get("eunis_niv3")
    npts_col = low.get("n_points") or low.get("effectif") or low.get("count")
    if niv3_col is None:
        raise KeyError(f"Colonne niv3 introuvable dans {args.report} (colonnes: {list(rep.columns)})")
    rep["_niv3_norm"] = rep[niv3_col].astype("string").str.strip().str.upper()
    if npts_col:
        rep["_npts"] = pd.to_numeric(rep[npts_col], errors="coerce")
        counts = rep.groupby("_niv3_norm")["_npts"].sum()
    else:
        logging.warning("Pas de colonne d'effectif trouvée dans %s -> comptage des lignes.", args.report)
        counts = rep.groupby("_niv3_norm").size()

    agg["modeled_n_points"] = agg["EUNIS_NIV3"].map(counts).fillna(0).astype(int)
    agg["is_modeled_in_report"] = agg["modeled_n_points"] > 0

    # --- 4. Choix par défaut du primary (documenté : min numérique, PAS écologique) ---
    def _numeric_key(code: str):
        try:
            return (0, int(code))
        except ValueError:
            return (1, code)

    default_primary = (
        work.assign(_key=work["CLC_RAMSAR_CODE"].map(_numeric_key))
        .sort_values(["EUNIS_NIV3", "_key"])
        .drop_duplicates("EUNIS_NIV3", keep="first")[["EUNIS_NIV3", "CLC_RAMSAR_CODE"]]
        .rename(columns={"CLC_RAMSAR_CODE": "clc_ramsar_primary_default"})
    )
    agg = agg.merge(default_primary, on="EUNIS_NIV3", how="left")

    # --- 5. Overrides (fusion tracée, pas d'édition manuelle du fichier final) ---
    if args.overrides and args.overrides.exists():
        overrides = read_csv_robust(args.overrides, dtype=str)
        missing_cols = set(OVERRIDES_COLUMNS) - set(overrides.columns)
        if missing_cols:
            raise KeyError(f"overrides CSV: colonnes manquantes {missing_cols}")
        overrides["EUNIS_NIV3"] = overrides["EUNIS_NIV3"].astype("string").str.strip().str.upper()
    else:
        overrides = pd.DataFrame(columns=OVERRIDES_COLUMNS)
        if args.overrides:
            overrides.to_csv(args.overrides, index=False)
            logging.info("Fichier overrides créé (vide) : %s — à compléter au fur et à mesure du dire d'expert.", args.overrides)

    agg = agg.merge(
        overrides[["EUNIS_NIV3", "clc_ramsar_primary_override"]],
        on="EUNIS_NIV3", how="left"
    )

    # --- 5bis. Overrides introduisant un code EUNIS_NIV3 absent de la source
    # brute (ex. niv2 seul type 'A1'/'A3'/'A4', promu depuis un cas ambigu
    # niv3 non résolvable côté step1 -- cf. demande_202). Le merge ci-dessus
    # est un left-join DEPUIS agg : un override sans ligne agg préexistante
    # n'a rien où s'attacher et disparaît silencieusement. On construit ici
    # une ligne synthétique pour ces cas : candidat unique = l'override
    # lui-même (donc non ambigu par construction), effectif recalculé depuis
    # le même rapport que les autres codes.
    codes_nouveaux = set(overrides["EUNIS_NIV3"]) - set(agg["EUNIS_NIV3"])
    if codes_nouveaux:
        logging.warning(
            "%d override(s) introduisent un EUNIS_NIV3 absent de la source brute "
            "(%s) -- ligne synthétique créée (candidat unique = l'override, "
            "non ambigu). Vérifier que c'est bien l'intention (ex. niv2 promu), "
            "pas une faute de frappe sur le code.",
            len(codes_nouveaux), sorted(codes_nouveaux)
        )
        nouveaux_rows = []
        for code in sorted(codes_nouveaux):
            val = overrides.loc[overrides["EUNIS_NIV3"] == code, "clc_ramsar_primary_override"].iloc[0]
            nouveaux_rows.append({
                "EUNIS_NIV3": code,
                "n_clc_ramsar": 1,
                "clc_ramsar_codes_original": val,
                "is_ambiguous": False,
                "EUNIS_2012_NAME": "",
                "modeled_n_points": int(counts.get(code, 0)),
                "is_modeled_in_report": counts.get(code, 0) > 0,
                "clc_ramsar_primary_default": val,
                "clc_ramsar_primary_override": val,
            })
        agg = pd.concat([agg, pd.DataFrame(nouveaux_rows)], ignore_index=True)

    # is_excluded_override : override PRÉSENT et valant explicitement le
    # sentinel EXCLU_SENTINEL -- distinct de "pas d'override du tout" (NaN,
    # jamais dans overrides.csv). Comparaison insensible à la casse/espaces.
    is_excluded_override = (
        agg["clc_ramsar_primary_override"].astype("string").str.strip().str.upper()
        == EXCLUDE_SENTINEL
    )

    agg["clc_ramsar_primary"] = agg["clc_ramsar_primary_override"].where(
        ~is_excluded_override, pd.NA
    ).fillna(agg["clc_ramsar_primary_default"])
    agg.loc[is_excluded_override, "clc_ramsar_primary"] = pd.NA

    has_real_override = agg["clc_ramsar_primary_override"].notna() & ~is_excluded_override
    agg["primary_source"] = "defaut_numerique_min"
    agg.loc[has_real_override, "primary_source"] = "override_expert"
    agg.loc[is_excluded_override, "primary_source"] = "override_expert_exclu"

    n_exclus = int(is_excluded_override.sum())
    if n_exclus:
        logging.info(
            "%d code(s) EUNIS explicitement exclus par override (clc_ramsar_primary "
            "laissé vide, primary_source='override_expert_exclu') : %s",
            n_exclus, sorted(agg.loc[is_excluded_override, "EUNIS_NIV3"].tolist())
        )

    # Alerte sur les ambigus modélisés sans override — priorité de revue
    todo = agg[agg["is_ambiguous"] & agg["is_modeled_in_report"] & agg["clc_ramsar_primary_override"].isna()]
    if not todo.empty:
        logging.warning(
            "%d codes ambigus ET réellement modélisés n'ont PAS encore d'override "
            "(choix par défaut numérique appliqué) : %s",
            len(todo), ", ".join(sorted(todo["EUNIS_NIV3"]))
        )

    # --- 6. Group1 (optionnel — à dire d'expert, cf. discussion) ---
    if args.group1_mapping and args.group1_mapping.exists():
        g1 = pd.read_csv(args.group1_mapping, dtype=str)
        g1_map = dict(zip(g1["clc_ramsar_primary"].astype(str).str.strip(),
                           g1["clc_ramsar_group1"].astype(str).str.strip()))
        agg["clc_ramsar_group1"] = agg["clc_ramsar_primary"].map(g1_map)
        missing_g1 = agg["clc_ramsar_group1"].isna().sum()
        if missing_g1:
            logging.warning("%d codes primary sans correspondance group1 dans %s.", missing_g1, args.group1_mapping)
    else:
        agg["clc_ramsar_group1"] = pd.NA
        logging.warning(
            "Pas de --group1-mapping fourni : colonne clc_ramsar_group1 laissée vide. "
            "À définir à dire d'expert avant toute analyse par groupe (cf. discussion)."
        )

    # --- 7. Écriture ---
    final_cols = [
        "EUNIS_NIV3", "n_clc_ramsar", "EUNIS_2012_NAME", "is_ambiguous",
        "is_modeled_in_report", "modeled_n_points", "clc_ramsar_codes_original",
        "clc_ramsar_primary", "clc_ramsar_group1", "primary_source",
    ]
    final = agg[final_cols].sort_values("EUNIS_NIV3").reset_index(drop=True)

    qa_modeled_ambiguous = final[final["is_ambiguous"] & final["is_modeled_in_report"]].sort_values(
        "modeled_n_points", ascending=False
    )[["EUNIS_NIV3", "modeled_n_points", "clc_ramsar_codes_original", "clc_ramsar_primary", "primary_source"]]

    with pd.ExcelWriter(out_path, engine="openpyxl") as xw:
        final.to_excel(xw, sheet_name="crosswalk_updated", index=False)
        qa_modeled_ambiguous.to_excel(xw, sheet_name="qa_modeled_ambiguous", index=False)
        overrides.to_excel(xw, sheet_name="overrides_applied", index=False)

    logging.info("=== FIN ÉTAPE 3 === Fichier écrit : %s", out_path)
    logging.info("Total codes: %d | ambigus: %d | ambigus+modélisés (à revoir en priorité): %d",
                 len(final), int(final["is_ambiguous"].sum()), len(qa_modeled_ambiguous))


if __name__ == "__main__":
    main()
