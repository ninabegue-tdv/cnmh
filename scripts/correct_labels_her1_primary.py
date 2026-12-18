"""
correct_labels_her1_primary.py
==================================
Correction des labels clc_ramsar_primary par hydroécorégion (HER1).

Différences par rapport à la version group1 :
  - COL_LABEL = "clc_ramsar_primary"  (au lieu de "clc_ramsar_group1")
  - La colonne produite est "clc_ramsar_primary_corrected"
  - Les règles sont dans regles_correction_her1_primary_v1_1.xlsx
  - Règles reformulées pour la nomenclature primary (voir ci-dessous)

CHANGEMENT (2026-08-20) — PRIMARY_CLASSES n'est plus codée en dur.
  Avant, cette liste était recopiée à la main et s'est retrouvée désynchronisée
  du crosswalk réel (5 codes utilisés par le crosswalk absents de la liste :
  4123, 4231, 5121, 5123, 5233 ; 2 codes dans la liste jamais produits par le
  crosswalk : 421, 521). Elle est maintenant dérivée à l'exécution directement
  depuis le fichier crosswalk (--crosswalk-path, colonne clc_ramsar_primary) --
  un seul point de vérité, plus de désynchronisation possible.

Résumé des changements de règles group1 → primary :
  R01-R08 : labels 423, 4121, 412, 511, 2313, 3112 — INCHANGÉES
            (ces classes existent identiquement dans primary)
  R09 (E4.2 MEDIT old=33→321) → reformulée en N01 (old=333→321)
            car E4.2 → primary=333 (pas 33 qui est un groupe group1)
  N02 (NOUVELLE) : B3.1-B3.4 ALPIN old=3321→332
            falaises marines (3321) impossibles en HER1 alpin → 332 (bare rock)
  R10 (B1.x/B2.x ALPIN old=33→331) → DÉSACTIVÉE
            en primary B1/B2 → 331/3311 sont déjà corrects ; old=33 inexistant
  R11 (G3.E NON_MONTAGNARD 3112→311) : INCHANGÉE

Notes écologiques sur les choix HER1 :
  - CEVENNES (CdHER1=8) est inclus dans les HER1 à régime méditerranéen (MEDIT)
    car son versant est/sud est à dominante subméditerranéenne (bioclimat sec,
    rivières intermittentes, absence de marée). Son versant nord/ouest est plus
    humide et tempéré → si des occurrences Cévennes paraissent aberrantes après
    correction, envisager de retirer CEVENNES des règles concernées dans l'Excel.
  - CORSE (CdHER1=16) est inclus dans MEDIT par sécurité (bioclimat méditerranéen
    strict, sans marée). Absent du fichier d'apprentissage actuel (0 points dans
    le log de la v1) — sans impact immédiat, mais anticipé pour les futures versions.
  - La règle N02 (B3.x en alpin) est une règle nouvelle sans équivalent en group1 :
    en group1, 3321 était une sous-classe de "33" et la distinction 3321 vs 332
    (marin vs continental) n'était pas possible.

Pipeline : étape 2 (correction labels)--> étape 3 (sampling) → étape 4 (isolation forest)

Dépendances :
    pip install geopandas pandas openpyxl pyogrio tqdm

USAGE :
    python correct_labels_her1_primary.py \
        --input-dir /path/to/output_ech_de_ref \
        --rules-file /path/to/regles_correction_her1_primary_v1_1.xlsx \
        --her1-file /path/to/HER1_sandre.gpkg \
        --crosswalk-path /path/to/eunis_to_clc_ramsar_singlecode_for_modeled_<date>.xlsx

NOTE DE PUBLICATION (dépôt public) :
    Les chemins locaux (D:\\, E:\\) ont été retirés et remplacés par des
    arguments de ligne de commande, tous obligatoires. Les fichiers de
    référence (règles HER1, crosswalk, couche HER1) ne sont pas fournis
    dans ce dépôt (données internes TdV / sources tierces sous licences
    propres).
"""

import argparse
import geopandas as gpd
import pandas as pd
from pathlib import Path
import logging
import sys
from tqdm import tqdm
from datetime import datetime

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
log = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# PARAMÈTRES FIXES (indépendants du jeu de données / de la machine)
# ─────────────────────────────────────────────────────────────────────────────

COL_X            = "geometry.x"
COL_Y            = "geometry.y"
COL_EUNIS        = "niv3"
COL_LABEL        = "clc_ramsar_primary"

CRS_POINTS       = 2154

RULES_SHEET      = "regles_correction"
HER1_LAYER       = None
COL_HER1_CODE    = "NomHER1"
CROSSWALK_SHEET  = "crosswalk_updated"

# ATTENTION : ce n'est PAS "la nomenclature clc_ramsar_group1" -- group1 est
# un REGROUPEMENT de classes clc_ramsar_primary (pouvant lui-même être à 2, 3
# ou 4 chiffres selon le regroupement), pas une liste de codes à part. Cette
# liste-ci est plus modeste : des codes CLC niveau 2 déjà rencontrés par
# erreur dans une colonne censée être clc_ramsar_primary -- un signal
# d'alerte empirique pour le diagnostic "avez-vous utilisé la bonne colonne ?",
# pas une définition de group1. Statique et modifiable à la main sans risque
# particulier : contrairement à PRIMARY_CLASSES, elle ne sert qu'à un warning
# informatif, jamais à garder/écarter/remapper un point.
GROUP1_ONLY = {11, 12, 13, 22, 33}

VERBOSE_REPORT   = True


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Correction des labels clc_ramsar_primary par hydroécorégion (HER1).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--input-dir", required=True,
                   help="Dossier contenant les tuiles points_unifies_tile-*.gpkg/.csv (sortie de step2).")
    p.add_argument("--rules-file", required=True,
                   help="Fichier Excel des règles de correction HER1 (ex. regles_correction_her1_primary_v1_1.xlsx).")
    p.add_argument("--her1-file", required=True,
                   help="Couche vectorielle des hydroécorégions (HER1), ex. HER1_sandre.gpkg.")
    p.add_argument("--crosswalk-path", required=True,
                   help="Fichier crosswalk EUNIS -> CLC-Ramsar (produit par step3_build_crosswalk.py), "
                        "utilisé pour dériver la nomenclature primary valide.")
    p.add_argument("--use-gpkg", action="store_true", default=True)
    p.add_argument("--use-csv", action="store_true", default=False)
    p.add_argument("--output-csv", default=None,
                   help="Défaut : <input-dir>/ech_de_ref_corrected_primary.csv")
    p.add_argument("--output-gpkg", default=None,
                   help="Défaut : <input-dir>/ech_de_ref_corrected_primary.gpkg")
    return p


# ─────────────────────────────────────────────────────────────────────────────
# 1. CHARGEMENT DES RÈGLES ET DE LA NOMENCLATURE PRIMARY VALIDE
# ─────────────────────────────────────────────────────────────────────────────

def load_rules(filepath: str, sheet: str) -> list[dict]:
    log.info(f"Chargement des règles : {filepath}")
    df = pd.read_excel(filepath, sheet_name=sheet, dtype=str)
    df.columns = df.columns.str.strip()
    df = df.dropna(subset=["old_label", "new_label"])
    df["old_label"] = df["old_label"].str.strip().astype(int)
    df["new_label"] = df["new_label"].str.strip().astype(int)
    df["actif"]     = df["actif"].str.strip().str.upper() == "TRUE"
    df["priorite"]  = df["priorite"].str.strip().str.upper()

    prio_order = {"CRITIQUE": 0, "MAJEUR": 1, "MINEUR": 2}
    df["_prio"] = df["priorite"].map(prio_order).fillna(99)
    df = df.sort_values("_prio").drop(columns="_prio")

    df_active = df[df["actif"]].copy()
    log.info(f"  {len(df)} règles lues — {len(df_active)} actives "
             f"({len(df) - len(df_active)} désactivées)")

    selfcorr = df_active[df_active["old_label"] == df_active["new_label"]]
    if len(selfcorr) > 0:
        for _, row in selfcorr.iterrows():
            log.warning(
                f"  ⚠ Règle auto-correction détectée : "
                f"old={row['old_label']} == new={row['new_label']} — ignorée"
            )
        df_active = df_active[df_active["old_label"] != df_active["new_label"]].copy()

    rules = []
    for _, row in df_active.iterrows():
        eunis_raw = str(row["eunis_codes"]).strip()
        her1_raw  = str(row["her1_noms"]).strip()
        rules.append({
            "eunis_codes" : None if eunis_raw == "*" else [e.strip() for e in eunis_raw.split("|")],
            "her1_codes"  : None if her1_raw  == "*" else [h.strip() for h in her1_raw.split("|")],
            "old_label"   : int(row["old_label"]),
            "new_label"   : int(row["new_label"]),
            "priorite"    : row["priorite"],
            "description" : str(row.get("description", "")).strip(),
        })
    return rules


def load_primary_classes_from_crosswalk(path: str, sheet: str = CROSSWALK_SHEET) -> set[int]:
    """
    Dérive l'ensemble des codes clc_ramsar_primary valides directement depuis
    le fichier crosswalk (colonne clc_ramsar_primary de la feuille
    crosswalk_updated), plutôt qu'une liste codée en dur. Un seul point de
    vérité : si le crosswalk change, cette liste suit automatiquement.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(
            f"Fichier crosswalk introuvable : {p}. Nécessaire pour dériver la "
            "liste des codes clc_ramsar_primary valides (remplace l'ancienne "
            "liste PRIMARY_CLASSES codée en dur)."
        )
    log.info(f"Chargement de la nomenclature primary depuis le crosswalk : {p.name}")
    df = pd.read_excel(p, sheet_name=sheet, dtype=str)
    if "clc_ramsar_primary" not in df.columns:
        raise KeyError(
            f"Colonne 'clc_ramsar_primary' absente de {p.name} (feuille {sheet}). "
            f"Colonnes disponibles : {list(df.columns)}"
        )
    codes: set[int] = set()
    n_invalid = 0
    for v in df["clc_ramsar_primary"].dropna().unique():
        try:
            codes.add(int(float(v)))
        except ValueError:
            n_invalid += 1
    if n_invalid > 0:
        log.warning(f"  {n_invalid} valeurs clc_ramsar_primary non convertibles en entier, ignorées.")
    log.info(f"  {len(codes)} codes primary valides dérivés du crosswalk.")
    return codes


# ─────────────────────────────────────────────────────────────────────────────
# 2. CHARGEMENT ET FUSION DES TUILES
# ─────────────────────────────────────────────────────────────────────────────

def load_tiles(input_dir: str, use_gpkg: bool, use_csv: bool,
               col_x: str, col_y: str, crs: int,
               primary_classes_valid: set[int],
               output_csv: str, output_gpkg: str) -> gpd.GeoDataFrame:
    folder = Path(input_dir)

    gpkg_files = sorted(folder.glob("points_unifies_tile-*.gpkg")) if use_gpkg else []
    csv_files  = sorted(folder.glob("points_unifies_tile-*.csv"))  if use_csv  else []

    output_stems = {Path(output_csv).stem, Path(output_gpkg).stem}
    gpkg_files = [f for f in gpkg_files if f.stem not in output_stems]
    csv_files  = [f for f in csv_files  if f.stem not in output_stems]

    gpkg_stems = {f.stem: f for f in gpkg_files}
    csv_stems  = {f.stem: f for f in csv_files}

    to_load_gpkg = list(gpkg_stems.values())
    to_load_csv  = [f for stem, f in csv_stems.items() if stem not in gpkg_stems]

    log.info(f"Inventaire dans {folder} :")
    log.info(f"  {len(to_load_gpkg)} GPKG à charger")
    log.info(f"  {len(to_load_csv)} CSV à charger (tuiles sans GPKG)")
    log.info(f"  Total tuiles : {len(to_load_gpkg) + len(to_load_csv)}")

    if len(to_load_gpkg) + len(to_load_csv) == 0:
        raise FileNotFoundError(
            f"Aucun fichier .gpkg ou .csv trouvé dans {folder}. "
            "Vérifier --input-dir et les extensions."
        )

    chunks = []

    if to_load_gpkg:
        log.info("Chargement des GPKG...")
        for f in tqdm(to_load_gpkg, desc="GPKG", unit="tuile"):
            try:
                gdf = gpd.read_file(f)
                gdf["_source_file"] = f.stem
                chunks.append(gdf)
            except Exception as e:
                log.warning(f"  Impossible de lire {f.name} : {e}")

    if to_load_csv:
        log.info("Chargement des CSV...")
        for f in tqdm(to_load_csv, desc="CSV", unit="tuile"):
            try:
                df = pd.read_csv(f)
                if col_x not in df.columns or col_y not in df.columns:
                    log.warning(f"  {f.name} : colonnes {col_x}/{col_y} manquantes — ignoré")
                    continue
                gdf = gpd.GeoDataFrame(
                    df,
                    geometry=gpd.points_from_xy(df[col_x], df[col_y]),
                    crs=f"EPSG:{crs}"
                )
                gdf["_source_file"] = f.stem
                chunks.append(gdf)
            except Exception as e:
                log.warning(f"  Impossible de lire {f.name} : {e}")

    if not chunks:
        raise RuntimeError("Aucune tuile chargée avec succès.")

    log.info(f"Fusion de {len(chunks)} tuiles...")
    merged = pd.concat(chunks, ignore_index=True)

    if not isinstance(merged, gpd.GeoDataFrame) or merged.geometry is None:
        raise RuntimeError("La fusion n'a pas produit un GeoDataFrame valide.")

    if merged.crs is None:
        merged = merged.set_crs(f"EPSG:{crs}")
    elif merged.crs.to_epsg() != crs:
        log.info(f"  Reprojection du fusionné : {merged.crs} → EPSG:{crs}")
        merged = merged.to_crs(f"EPSG:{crs}")

    log.info(f"  Fusionné : {len(merged)} points au total")

    for col in [COL_EUNIS, COL_LABEL]:
        if col not in merged.columns:
            raise ValueError(
                f"Colonne obligatoire manquante dans les tuiles : '{col}'. "
                f"Colonnes disponibles : {list(merged.columns)}"
            )

    before_dtype = merged[COL_LABEL].dtype
    merged[COL_LABEL] = pd.to_numeric(merged[COL_LABEL], errors="coerce").astype("Int64")
    n_invalid = merged[COL_LABEL].isna().sum()
    if n_invalid > 0:
        log.warning(
            f"  {n_invalid} valeurs non convertibles dans '{COL_LABEL}' → NaN "
            "(labels non numériques ignorés pour la correction)"
        )
    log.info(
        f"  Colonne '{COL_LABEL}' : {before_dtype} → Int64 "
        f"(valeurs distinctes : {merged[COL_LABEL].nunique()})"
    )

    merged[COL_EUNIS] = merged[COL_EUNIS].astype(str).str.strip()

    # Vérification contre la nomenclature primary dérivée du crosswalk
    # (remplace l'ancienne liste PRIMARY_CLASSES codée en dur).
    observed = set(merged[COL_LABEL].dropna().astype(int).unique())
    group1_found = observed & GROUP1_ONLY
    if group1_found:
        log.warning(
            f"  ⚠ Labels détectés qui n'existent qu'en group1 (pas en primary) : "
            f"{sorted(group1_found)}. "
            f"Vérifier que COL_LABEL='{COL_LABEL}' est bien la colonne clc_ramsar_PRIMARY "
            f"et non clc_ramsar_group1."
        )
    unknown = observed - primary_classes_valid - GROUP1_ONLY
    if unknown:
        log.warning(
            f"  ⚠ Labels inconnus (absents du crosswalk ET de GROUP1_ONLY) : {sorted(unknown)}. "
            "Possibles valeurs NaN, codes non référencés, ou crosswalk désynchronisé "
            "(vérifier --crosswalk-path pointe bien vers la version en vigueur)."
        )

    return merged


# ─────────────────────────────────────────────────────────────────────────────
# 3. SPATIAL JOIN HER1
# ─────────────────────────────────────────────────────────────────────────────

def spatial_join_her1(points: gpd.GeoDataFrame, her1_file: str,
                      her1_layer, col_code: str) -> gpd.GeoDataFrame:

    log.info(f"Chargement HER1 : {her1_file}")
    her1 = gpd.read_file(her1_file, layer=her1_layer)
    log.info(f"  {len(her1)} polygones HER1 — colonnes : {list(her1.columns)}")

    if col_code not in her1.columns:
        raise ValueError(
            f"Colonne '{col_code}' introuvable dans HER1. "
            f"Colonnes disponibles : {list(her1.columns)}"
        )

    if points.crs != her1.crs:
        log.info(f"  Reprojection points : {points.crs} → {her1.crs}")
        points = points.to_crs(her1.crs)

    points = points.copy()
    points["_pid"] = range(len(points))

    log.info("Spatial join points ↔ HER1 (one-shot sur les tuiles fusionnées)...")
    joined = gpd.sjoin(
        points[["_pid", points.geometry.name]],
        her1[[col_code, her1.geometry.name]],
        how="left",
        predicate="within"
    )

    # Diagnostic : colonnes réellement produites par le sjoin
    log.info(f"  Colonnes après sjoin : {list(joined.columns)}")

    joined = joined.drop(columns=["index_right"], errors="ignore")

    # Rename sécurisé : col_code peut apparaître suffixé (_left/_right) selon geopandas
    if col_code in joined.columns:
        joined = joined.rename(columns={col_code: "her1_code"})
    elif f"{col_code}_right" in joined.columns:
        joined = joined.rename(columns={f"{col_code}_right": "her1_code"})
    else:
        # Fallback : chercher toute colonne contenant col_code
        candidates = [c for c in joined.columns if col_code.lower() in c.lower()]
        if candidates:
            log.warning(f"  Colonne '{col_code}' introuvable telle quelle — utilisation de '{candidates[0]}'")
            joined = joined.rename(columns={candidates[0]: "her1_code"})
        else:
            raise KeyError(
                f"Colonne '{col_code}' introuvable après sjoin. "
                f"Colonnes disponibles : {list(joined.columns)}"
            )

    # Dédoublonnage sur _pid
    n_before = len(joined)
    joined = joined.drop_duplicates(subset=["_pid"], keep="first")
    n_dupes = n_before - len(joined)
    if n_dupes > 0:
        log.warning(
            f"  {n_dupes} doublons après sjoin HER1 supprimés "
            f"({n_dupes/n_before*100:.1f}%)."
        )

    # Merge sur GeoDataFrame original
    out = points.merge(
        joined[["_pid", "her1_code"]],
        on="_pid",
        how="left"
    ).drop(columns=["_pid"])

    n_missing = int(out["her1_code"].isna().sum())
    if n_missing > 0:
        log.warning(
            f"  {n_missing} points sans HER1 ({n_missing/len(out)*100:.1f}%) "
            "— hors emprise ou erreur géométrique → label conservé tel quel"
        )

    out["her1_code"] = out["her1_code"].astype(str).str.strip()

    log.info(f"  Distribution HER1 :\n{out['her1_code'].value_counts().to_string()}")
    return out


# ─────────────────────────────────────────────────────────────────────────────
# 4. APPLICATION DES RÈGLES
# ─────────────────────────────────────────────────────────────────────────────

def apply_correction_rules(gdf: gpd.GeoDataFrame, rules: list[dict],
                           col_eunis: str, col_label: str) -> gpd.GeoDataFrame:
    """
    Applique les règles de correction dans l'ordre (first-match wins).
    Produit trois colonnes :
      - clc_ramsar_primary_corrected : label final (= original si aucune règle)
      - correction_appliquee         : description de la règle déclenchée (vide sinon)
      - correction_priorite          : priorité de la règle appliquée
    """
    COL_CORRECTED = "clc_ramsar_primary_corrected"

    gdf = gdf.copy()
    gdf[COL_CORRECTED]          = gdf[col_label].copy()
    gdf["correction_appliquee"] = ""
    gdf["correction_priorite"]  = ""

    total = 0
    for rule in rules:
        mask = (gdf[COL_CORRECTED] == rule["old_label"])
        if rule["eunis_codes"] is not None:
            mask &= gdf[col_eunis].isin(rule["eunis_codes"])
        if rule["her1_codes"] is not None:
            mask &= gdf["her1_code"].isin(rule["her1_codes"])
        # First-match wins : ne corriger que les points pas encore traités
        mask &= (gdf["correction_appliquee"] == "")

        n = int(mask.sum())
        if n > 0:
            gdf.loc[mask, COL_CORRECTED]          = rule["new_label"]
            gdf.loc[mask, "correction_appliquee"]  = rule["description"]
            gdf.loc[mask, "correction_priorite"]   = rule["priorite"]
            total += n
            log.info(
                f"  [{rule['priorite']:8s}] {rule['old_label']} → {rule['new_label']} "
                f"| {n:>6} points | EUNIS={rule['eunis_codes']} | HER1={rule['her1_codes']}"
            )

    log.info(
        f"\n  Total corrections : {total} / {len(gdf)} points "
        f"({total/len(gdf)*100:.2f}%)"
    )
    return gdf


# ─────────────────────────────────────────────────────────────────────────────
# 5. RAPPORT
# ─────────────────────────────────────────────────────────────────────────────

def generate_report(gdf: gpd.GeoDataFrame, col_label: str) -> None:
    COL_CORRECTED = "clc_ramsar_primary_corrected"
    corrected = gdf[gdf["correction_appliquee"] != ""]

    print("\n" + "=" * 70)
    print("RAPPORT DE CORRECTION — clc_ramsar_primary")
    print("=" * 70)
    print(f"\nPoints totaux (tuiles fusionnées) : {len(gdf)}")
    print(f"Points corrigés                   : {len(corrected)} "
          f"({len(corrected)/len(gdf)*100:.2f}%)")

    if len(corrected) == 0:
        print("\nAucune correction appliquée — vérifier les noms HER1, EUNIS et labels primary.")
        return

    print("\n--- Par priorité ---")
    print(corrected["correction_priorite"].value_counts().to_string())

    print("\n--- Par règle ---")
    summary = (
        corrected
        .groupby([col_label, COL_CORRECTED, "correction_appliquee"])
        .size().reset_index(name="n")
        .sort_values("n", ascending=False)
    )
    for _, row in summary.iterrows():
        print(f"  {row[col_label]:>6} → {row[COL_CORRECTED]:<6} | "
              f"n={row['n']:>6} | {str(row['correction_appliquee'])[:70]}")

    print(f"\n--- Distribution {col_label} AVANT correction ---")
    print(gdf[col_label].value_counts().to_string())

    print(f"\n--- Distribution {COL_CORRECTED} APRÈS correction ---")
    print(gdf[COL_CORRECTED].value_counts().to_string())

    print("=" * 70 + "\n")


# ─────────────────────────────────────────────────────────────────────────────
# 6. EXPORT
# ─────────────────────────────────────────────────────────────────────────────

def save_output(gdf: gpd.GeoDataFrame, out_csv: str, out_gpkg: str) -> None:
    """
    Exporte :
      - CSV sans géométrie → pour l'isolation forest (étape suivante)
      - GPKG avec géométrie → pour vérification dans QGIS
    """
    df_out = gdf.drop(columns=["geometry"], errors="ignore")
    df_out.to_csv(out_csv, index=False)
    log.info(f"CSV exporté  : {out_csv}  ({len(df_out)} lignes)")

    gdf.to_file(out_gpkg, driver="GPKG")
    log.info(f"GPKG exporté : {out_gpkg}  ({len(gdf)} entités)")


# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────

def main():
    args = build_parser().parse_args()

    input_dir = args.input_dir
    output_csv = args.output_csv or str(Path(input_dir) / "ech_de_ref_corrected_primary.csv")
    output_gpkg = args.output_gpkg or str(Path(input_dir) / "ech_de_ref_corrected_primary.gpkg")

    # Log sauvegardé sur disque, en plus de la console -- même dossier que la
    # sortie (output_gpkg), daté pour ne jamais écraser un run précédent.
    Path(output_gpkg).parent.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = str(Path(output_gpkg).with_name(f"correct_labels_her1_{timestamp}.log"))
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logging.getLogger().addHandler(file_handler)
    log.info(f"Log de ce run également sauvegardé dans : {log_path}")

    log.info("=" * 60)
    log.info("  Correction labels clc_ramsar_PRIMARY")
    log.info("  Nomenclature : clc_ramsar_primary (dérivée du crosswalk)")
    log.info("  Pipeline : étape 2 (sampling) → étape 3 (correction)")
    log.info("=" * 60 + "\n")

    primary_classes_valid = load_primary_classes_from_crosswalk(args.crosswalk_path, CROSSWALK_SHEET)

    rules = load_rules(args.rules_file, RULES_SHEET)

    merged = load_tiles(
        input_dir, args.use_gpkg, args.use_csv,
        COL_X, COL_Y, CRS_POINTS,
        primary_classes_valid,
        output_csv, output_gpkg,
    )

    merged_her1 = spatial_join_her1(merged, args.her1_file, HER1_LAYER, COL_HER1_CODE)

    log.info(f"\nApplication des {len(rules)} règles actives...")
    corrected = apply_correction_rules(merged_her1, rules, COL_EUNIS, COL_LABEL)

    if VERBOSE_REPORT:
        generate_report(corrected, COL_LABEL)

    save_output(corrected, output_csv, output_gpkg)

    log.info("=== Terminé — fichiers prêts pour le sampling (ou patch post-correction) ===")


if __name__ == "__main__":
    main()
