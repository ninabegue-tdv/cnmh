"""
patch_post_correction.py
========================
Étape 3b — Patch post-correction des labels clc_ramsar_primary.

Position dans la pipeline :
    VF_traitement_points
        → correct_labels_her1_primary.py   [produit ech_de_ref_corrected_primary.gpkg]
            → patch_post_correction.py         [CE SCRIPT]
                → sampling
                    → detect_outliers

Ce script effectue cinq opérations sur le fichier corrigé :

    1. INTÉGRATION DES QUADRATS OFB (EN PREMIER, cf. décision 2026-09)
       Les quadrats de validation OFB (OFB_Quadrats_validation_data.shp)
       sont convertis depuis la nomenclature OFB/Ramsar vers clc_ramsar_primary,
       puis ajoutés au jeu fusionné -- AVANT le remplacement des tuiles à dire
       d'expert (inversion par rapport aux versions antérieures du script).
       Raison : le remplacement d'une tuile (étape 2) résout les doublons
       géométriques entre l'ajout expert et "le reste du jeu" au moment où il
       s'exécute (cf. compare_and_resolve_duplicates). Si l'OFB est intégré
       APRÈS, un quadrat OFB géographiquement superposé à un point d'une
       tuile déjà validée n'est jamais comparé ni dédoublonné -- angle mort
       identifié en 2026-09. En intégrant l'OFB en premier, ces quadrats
       font partie du "reste du jeu" vu par CHAQUE remplacement de tuile et
       bénéficient donc du même dédoublonnage (l'ajout expert prime).

    2. REMPLACEMENT DES TUILES VALIDÉES À DIRE D'EXPERT (BOUCLE GÉNÉRIQUE)
       Toutes les tuiles listées dans --validated-tiles-mapping sont traitées
       une à une : les points de la tuile d'origine (identifiés via
       _source_file) sont supprimés puis remplacés par la version validée.
       Ce mécanisme n'est PAS limité à un nombre fixe de tuiles -- il est
       conçu pour monter en charge jusqu'aux 280 tuiles du projet au fur et à
       mesure de leur validation. Ajouter une tuile validée = ajouter une
       ligne dans le fichier de correspondance, pas modifier ce script. La
       mécanique de remplacement elle-même (suppression totale des points
       _source_file, dédoublonnage géométrique, réassignation à la grille
       officielle) est INCHANGÉE par rapport à la version précédente -- seul
       l'ORDRE avec l'OFB (étape 1 ci-dessus) a changé.

    3. HOMOGÉNÉISATION DE LA TABLE ATTRIBUTAIRE
       Toutes les sources sont alignées sur le schéma de colonnes cible
       (colonnes manquantes remplies avec des valeurs vides/NaN).

    4. DIAGNOSTIC DES CLASSES NOUVELLES/RARES INTRODUITES PAR LE PATCH
       Contrairement à la conversion automatique en masse (VF_traitement_points),
       l'expert qui révise une tuile ou les quadrats OFB peut assigner
       n'importe quelle classe de la nomenclature CLC-Ramsar complète, pas
       seulement celles déjà représentées dans le jeu de données. Ça peut
       introduire des classes totalement nouvelles, ou aggraver une classe déjà
       rare -- sans qu'aucun signal ne le montre nulle part ailleurs dans le
       pipeline. Ce diagnostic est calculé séparément pour CHAQUE tuile validée
       et pour l'OFB, pour savoir laquelle est responsable de quoi.

       ⚠ LIMITE IMPORTANTE DE CE DIAGNOSTIC (cf. _diag_step_classes) :
       le statut "RARE_APRES_CETTE_ETAPE" signifie seulement que la classe
       reste sous le seuil APRÈS le passage de cette étape -- ça ne veut PAS
       dire que cette étape a CAUSÉ la rareté. Une classe déjà rare avant
       cette étape (ex. 10 points avant, seuil=50) et à laquelle cette étape
       en ajoute quelques-uns sans dépasser le seuil sera signalée comme
       "RARE_APRES_CETTE_ETAPE" pour cette étape, même si elle l'était déjà
       avant que cette étape n'intervienne. Seul le statut "NOUVELLE_ET_RARE"
       indique une responsabilité certaine (la classe n'existait nulle part
       avant le patch dans son ensemble, et cette étape l'introduit sous le
       seuil). Pour distinguer précisément les deux, comparer la colonne
       effectif_avant_etape_cumule (déjà rare avant ?) à sous_seuil_apres.
       ⚠ Avec l'inversion d'ordre (OFB en premier), "avant cette étape" pour
       l'OFB signifie désormais "avant tout patch" -- les deux notions
       coïncident pour cette étape spécifiquement, ce qui n'était pas le cas
       auparavant.

    5. DIAGNOSTIC DE COHÉRENCE EXPERT vs BASE
       Pour CHAQUE tuile validée, compare la distribution des classes des
       points de BASE supprimés (avant révision) à celle des points ajoutés
       par l'EXPERT (après révision), tuile par tuile -- pas seulement au
       niveau des doublons géométriques exacts (cf. compare_and_resolve_
       duplicates, qui ne compare que des paires de points à la même
       position). Objectif : détecter si l'expert a globalement confirmé la
       classification de base (distributions proches) ou l'a fortement
       réorientée (distributions disjointes, à vérifier avec Anis --
       changement d'appréciation légitime, tuile mal appariée, ou erreur).
       Ne modifie ni ne filtre aucune donnée -- purement un rapport, exporté
       dans diag_coherence_expert_vs_base_patch.csv (cf. diag_coherence_
       expert_vs_base et save_diag_coherence).

Schéma de colonnes cible (issu de correct_labels_her1_primary.py) :
    niv3, niv2, niv1, source, EUNIS_CODE,
    clc_ramsar_primary, clc_ramsar_primary_corrected,
    correction_appliquee, correction_priorite,
    her1_code, _source_file, geometry

Nomenclature OFB → clc_ramsar_primary :
    Codes directs (identiques)   : 121, 122, 124, 131, 213, 231, 244,
                                   331, 332, 411, 412, 421, 422, 423,
                                   511, 512, 1311, 2313, 3112, 3241,
                                   3311, 3321, 4111
    Codes tronqués (2 chiffres)  : 21→211, 22→221, 31→311, 32→321, 33→331
    Remapping Ramsar→primary     : 521→521 (Coastal lagoons, nouvelle classe),
                                   522→422 (Estuaries → Salines/estuaires)
    Écartés (urbain/artificiel)  : 11, 13, 14
    Écartés (rares/hors périmètre): 5129, 5130, 5131, 5132

FICHIER DE CORRESPONDANCE DES TUILES VALIDÉES (--validated-tiles-mapping) :
    CSV avec les colonnes :
      - stem_source_file      : valeur de _source_file à remplacer
                                 (ex. "points_unifies_tile-206.0")
      - fichier_remplacement   : nom du fichier GPKG validé, dans
                                 --validated-tiles-dir (ex. "points_unifies_tile-camargue.gpkg")
      - source_label           : valeur à écrire dans la colonne "source"
                                 (ex. "local_camargue")
      - nom_tuile              : nom d'affichage pour les logs (ex. "206-Camargue")
      - remap_json             : (optionnel) dict JSON de remapping des codes
                                 CLC niveau 2 vers primary, spécifique à cette
                                 tuile (ex. {"21": 2313, "31": 3112, "11": null}).
                                 Laisser vide si aucun remapping nécessaire.

Notes :
    - La colonne clc_ramsar_primary_corrected est copiée depuis clc_ramsar_primary
      pour les nouvelles sources (pas de correction HER1 appliquée ici — si besoin,
      relancer correct_labels sur l'ensemble après patch).
    - Les tuiles de remplacement ont seulement la colonne CLC_Ramsar : toutes les
      autres colonnes sont remplies avec des valeurs vides.
    - Le fichier de sortie remplace --input-gpkg (ou écrit dans --output-gpkg si défini).
    - Si le fichier de remplacement d'une tuile est introuvable, cette tuile est
      SAUTÉE (avec une erreur loggée) plutôt que de stopper tout le run -- utile
      quand le nombre de tuiles validées grandit et qu'un fichier peut manquer
      ponctuellement.

Dépendances :
    pip install geopandas pandas pyogrio tqdm openpyxl

USAGE :
    python patch_post_correction.py \
        --input-gpkg /path/to/ech_de_ref_corrected_primary.gpkg \
        --output-gpkg /path/to/ech_de_ref_corrected_primary_patched.gpkg \
        --output-csv /path/to/ech_de_ref_corrected_primary_patched.csv \
        --validated-tiles-dir /path/to/Test_local \
        --ofb-shp /path/to/OFB_Quadrats_validation_data.shp \
        --crosswalk-path /path/to/eunis_to_clc_ramsar_singlecode_for_modeled_<date>.xlsx \
        --tiles-gpkg /path/to/tuiles.gpkg

NOTE DE PUBLICATION (dépôt public) :
    Les chemins locaux (D:\\, E:\\) ont été retirés et remplacés par des
    arguments de ligne de commande. --validated-tiles-mapping est dérivé par
    défaut de --validated-tiles-dir (tiles_validees_mapping.csv) sauf
    indication contraire. Les fichiers de référence (quadrats OFB, grille des
    tuiles, tuiles validées, crosswalk) ne sont pas fournis dans ce dépôt
    (données internes TdV / sources tierces sous licences propres).
"""

import argparse
import geopandas as gpd
import pandas as pd
from pathlib import Path
import logging
import sys
import json
from datetime import datetime

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
log = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# PARAMÈTRES FIXES (indépendants du jeu de données / de la machine)
# ─────────────────────────────────────────────────────────────────────────────

# CRS de référence
CRS = 2154

# Colonne label dans les tuiles de remplacement
COL_CLC_TUILES = "CLC_Ramsar"

# Colonnes OFB
COL_OFB_LULC = "LULC_Obs"

# Seuil d'effectif en dessous duquel une classe est jugée "rare" pour le
# diagnostic par étape. Aligné par défaut sur min_samples_niv3 du pipeline
# principal -- ajuster si besoin (cf. --min-samples-diag).
MIN_SAMPLES_DIAG = 50

# Colonne sur laquelle porte le diagnostic classes nouvelles/rares -- c'est la
# colonne réellement utilisée pour l'entraînement en aval (pas clc_ramsar_primary
# brut, qui n'a pas encore/plus l'éventuelle correction HER1).
COL_DIAG = "clc_ramsar_primary_corrected"

CROSSWALK_SHEET = "crosswalk_updated"

# Classes clc_ramsar_primary légitimes mais structurellement absentes du
# crosswalk EUNIS -- pas un oubli à corriger dans le crosswalk lui-même,
# certaines classes n'ont simplement jamais de code EUNIS source (assignées
# uniquement via l'OFB/nomenclature Ramsar, cf. OFB_TO_CLC). Sans cette
# liste, load_primary_classes_from_crosswalk() les traite comme invalides
# et elles sont silencieusement écartées -- constaté le 2026-09-23 : 4440
# points 521 (Lagunes côtières) déjà en base + les quadrats OFB 521 de ce
# run + une partie des points 521 de la tuile 206-Camargue, perdus sur les
# trois fronts à la fois avant ce correctif.
EXTRA_VALID_PRIMARY_CLASSES: set[int] = {521}

# Interrupteur UNIQUE pour toutes les sources ajoutées par ce script (tuiles
# validées ET quadrats OFB) : si True, les codes hors nomenclature primary
# rencontrés sont remappés vers un sous-code plausible (cf. remap par tuile
# et OFB_TO_CLC_2DIGIT_FALLBACK ci-dessous) -- comportement historique. Si
# False, ces points sont ÉCARTÉS plutôt que de deviner à leur place -- cohérent
# avec le choix de travailler en primary (pas group1) plutôt qu'en devinant un
# sous-code non garanti.
APPLY_2DIGIT_REMAP = True


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Étape 3b — Patch post-correction des labels clc_ramsar_primary.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--input-gpkg", required=True,
                   help="Fichier produit par correct_labels_her1_primary.py "
                        "(ech_de_ref_corrected_primary.gpkg).")
    p.add_argument("--output-gpkg", required=True,
                   help="Fichier de sortie GPKG (peut être le même pour écraser, ou différent).")
    p.add_argument("--output-csv", required=True,
                   help="Fichier de sortie CSV (sans géométrie).")
    p.add_argument("--validated-tiles-dir", required=True,
                   help="Dossier contenant les tuiles validées à dire d'expert + leur "
                        "fichier de correspondance.")
    p.add_argument("--validated-tiles-mapping", default=None,
                   help="Défaut : <validated-tiles-dir>/tiles_validees_mapping.csv")
    p.add_argument("--ofb-shp", required=True,
                   help="Shapefile des quadrats de validation OFB "
                        "(OFB_Quadrats_validation_data.shp).")
    p.add_argument("--crosswalk-path", required=True,
                   help="Fichier crosswalk EUNIS -> CLC-Ramsar (produit par "
                        "step3_build_crosswalk.py).")
    p.add_argument("--tiles-gpkg", default=None,
                   help="Grille officielle des tuiles nationales (optionnel) -- utilisée "
                        "pour réassigner _source_file en cas de débordement détecté.")
    p.add_argument("--min-samples-diag", type=int, default=MIN_SAMPLES_DIAG,
                   help="Seuil d'effectif en dessous duquel une classe est jugée rare "
                        "pour le diagnostic par étape.")
    return p


# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTES
# ─────────────────────────────────────────────────────────────────────────────

# Schéma de colonnes cible (hors geometry)
TARGET_COLS = [
    "niv3", "niv2", "niv1", "source", "EUNIS_CODE",
    "clc_ramsar_primary", "clc_ramsar_primary_corrected",
    "correction_appliquee", "correction_priorite",
    "her1_code", "_source_file",
]

# Table de correspondance OFB LULC_Obs → clc_ramsar_primary
# None = écarté volontairement
OFB_TO_CLC: dict[int, int | None] = {
    # Codes directs (identiques dans primary)
    121: 121,  122: 122,  124: 124,  131: 131,
    213: 213,  231: 231,  244: 244,
    331: 331,  332: 332,
    411: 411,  412: 412,  421: 421,  422: 422,  423: 423,
    511: 511,  512: 512,
    1311: 1311,  2313: 2313,  3112: 3112,  3241: 3241,
    3311: 3311,  3321: 3321,  4111: 4111,
    # Remapping Ramsar/MedWet → primary
    521: 521,  # Coastal lagoons → 521 (nouvelle classe primary)
    522: 422,  # Estuaries → Salines/estuaires (le plus proche dans primary)
    # Écartés : zones urbaines (masquées en post-traitement)
    11: None,   # Tissu urbain continu/discontinu groupé
    13: None,   # Extraction/chantiers groupé
    14: None,   # Zones vertes urbaines groupé
    # Écartés : rares ou hors périmètre
    4123: 4123,  # Forested peatlands -- inclus depuis 2026-09-23 (décision Nina)
    5129: None,  # Aquaculture ponds
    5130: None,  # Farm ponds <8ha
    5131: None,  # Water storage >8ha (réservoirs)
    5132: None,  # Wastewater treatment areas
}

# Fallback pour les codes hors nomenclature primary (2 chiffres) rencontrés
# dans LULC_Obs -- un choix arbitraire de sous-code plausible, PAS une
# correspondance certaine. Utilisé uniquement si APPLY_2DIGIT_REMAP=True ;
# sinon ces points sont écartés.
OFB_TO_CLC_2DIGIT_FALLBACK: dict[int, int | None] = {
    21: 211,   # Terres arables → Terres arables non irriguées
    22: 221,   # Vignes/vergers → Vignobles
    31: 311,   # Forêts feuillus → Forêts de feuillus
    32: 321,   # Pelouses → Pelouses et parcours naturels
    33: 331,   # Végétation éparse → Végétation clairsemée
}


# ─────────────────────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def _safe_to_crs(gdf: gpd.GeoDataFrame, crs: int) -> gpd.GeoDataFrame:
    if gdf.crs is None:
        log.warning("  CRS absent — attribution EPSG:%d par défaut", crs)
        return gdf.set_crs(f"EPSG:{crs}")
    if gdf.crs.to_epsg() != crs:
        log.info("  Reprojection %s → EPSG:%d", gdf.crs, crs)
        return gdf.to_crs(f"EPSG:{crs}")
    return gdf


def _align_to_schema(gdf: gpd.GeoDataFrame, source_label: str,
                     source_file_stem: str) -> gpd.GeoDataFrame:
    """
    Aligne un GeoDataFrame sur TARGET_COLS.
    - Colonnes manquantes → remplies avec pd.NA (string vide pour correction_*)
    - source et _source_file forcés aux valeurs fournies
    - clc_ramsar_primary_corrected copié depuis clc_ramsar_primary si absent
    """
    gdf = gdf.copy()
    gdf["source"]        = source_label
    gdf["_source_file"]  = source_file_stem

    for col in TARGET_COLS:
        if col not in gdf.columns:
            if col in ("correction_appliquee", "correction_priorite", "her1_code",
                       "niv3", "niv2", "niv1", "EUNIS_CODE"):
                gdf[col] = ""
            else:
                gdf[col] = pd.NA

    # clc_ramsar_primary_corrected = clc_ramsar_primary si non renseigné
    if gdf["clc_ramsar_primary_corrected"].isna().all():
        gdf["clc_ramsar_primary_corrected"] = gdf["clc_ramsar_primary"]

    # Garder uniquement TARGET_COLS + geometry dans l'ordre
    keep = TARGET_COLS + [gdf.geometry.name]
    return gdf[[c for c in keep if c in gdf.columns]]


def _diag_step_classes(
    gdf_before_step: gpd.GeoDataFrame,
    gdf_added: gpd.GeoDataFrame,
    gdf_baseline_original: gpd.GeoDataFrame,
    step_label: str,
    min_samples: int = MIN_SAMPLES_DIAG,
    col: str = COL_DIAG,
) -> pd.DataFrame:
    """
    Diagnostic PAR ÉTAPE (une tuile ou l'OFB) des classes CLC-Ramsar que
    cette étape précise introduit ou rend/maintient minoritaires.

    ⚠ LIMITE : "RARE_APRES_CETTE_ETAPE" ne signifie PAS que cette étape a
    rendu la classe rare -- seulement qu'elle reste sous le seuil après son
    passage. Une classe déjà rare avant cette étape et qui reçoit quelques
    points supplémentaires sans dépasser le seuil aura ce statut, même si la
    rareté préexistait. Seul "NOUVELLE_ET_RARE" indique une responsabilité
    certaine de cette étape (classe absente de gdf_baseline_original).
    Comparer effectif_avant_etape_cumule à min_samples pour distinguer les
    deux cas manuellement si besoin.

    Trois points de comparaison, volontairement distincts :
      - gdf_baseline_original : le jeu AVANT tout patch (toutes étapes confondues)
        -> sert à savoir si la classe était connue AVANT LE PATCH DANS SON ENSEMBLE.
      - gdf_before_step : le jeu cumulé juste AVANT cette étape précise
        -> sert à calculer l'effectif cumulé après, et à qui imputer la responsabilité
           si plusieurs étapes touchent la même classe.
      - gdf_added : les points ajoutés PAR cette étape précise (gdf_repl ou gdf_ofb)
        -> sert à savoir combien de points cette étape apporte à chaque classe.

    Ne modifie ni ne filtre aucune donnée -- purement un rapport.
    """
    cols_out = [
        "etape", "classe", "effectif_ajoute_par_etape",
        "effectif_avant_etape_cumule", "effectif_apres_etape_cumule",
        "connue_avant_tout_patch", "sous_seuil_apres", "statut",
    ]
    if gdf_added is None or gdf_added.empty or col not in gdf_added.columns:
        return pd.DataFrame(columns=cols_out)

    vc_baseline = (gdf_baseline_original[col].value_counts()
                   if col in gdf_baseline_original.columns else pd.Series(dtype="Int64"))
    vc_before = (gdf_before_step[col].value_counts()
                 if col in gdf_before_step.columns else pd.Series(dtype="Int64"))
    vc_added = gdf_added[col].value_counts()

    rows = []
    for classe, n_ajoute in vc_added.items():
        if pd.isna(classe):
            continue
        n_avant = int(vc_before.get(classe, 0))
        n_apres = n_avant + int(n_ajoute)
        connue_avant_patch = classe in vc_baseline.index
        sous_seuil = n_apres < min_samples

        if not connue_avant_patch and sous_seuil:
            statut = "NOUVELLE_ET_RARE"
        elif not connue_avant_patch:
            statut = "NOUVELLE_OK"
        elif sous_seuil:
            statut = "RARE_APRES_CETTE_ETAPE"
        else:
            statut = "OK"

        rows.append({
            "etape": step_label,
            "classe": classe,
            "effectif_ajoute_par_etape": int(n_ajoute),
            "effectif_avant_etape_cumule": n_avant,
            "effectif_apres_etape_cumule": n_apres,
            "connue_avant_tout_patch": connue_avant_patch,
            "sous_seuil_apres": sous_seuil,
            "statut": statut,
        })

    diag = pd.DataFrame(rows, columns=cols_out).sort_values("effectif_apres_etape_cumule")

    flagged = diag[diag["statut"].isin(["NOUVELLE_ET_RARE", "RARE_APRES_CETTE_ETAPE"])]
    if not flagged.empty:
        deja_rare_avant = flagged[flagged["effectif_avant_etape_cumule"] >= min_samples]
        log.warning(
            "  [DIAG %s] %d classe(s) à surveiller (nouvelle et/ou sous le seuil %d). "
            "Rappel : 'RARE_APRES_CETTE_ETAPE' ne veut pas dire que cette étape a "
            "causé la rareté (%d des %d signalées étaient déjà sous le seuil avant "
            "cette étape) :\n%s",
            step_label, len(flagged), min_samples,
            len(flagged) - len(deja_rare_avant), len(flagged),
            flagged.to_string(index=False)
        )
    else:
        log.info("  [DIAG %s] Aucune classe nouvelle ni rendue rare par cette étape.", step_label)

    return diag


def load_primary_classes_from_crosswalk(path: str, sheet: str = CROSSWALK_SHEET) -> set[int]:
    """
    Dérive l'ensemble des codes clc_ramsar_primary valides directement depuis
    le fichier crosswalk (même mécanisme que dans correct_labels_her1_primary.py --
    un seul concept, dupliqué en code mais jamais en données : les deux
    scripts lisent le MÊME fichier crosswalk à l'exécution, donc jamais de
    désynchronisation possible entre eux).
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(
            f"Fichier crosswalk introuvable : {p}. Nécessaire pour dériver la "
            "liste des codes clc_ramsar_primary valides."
        )
    log.info("Chargement de la nomenclature primary depuis le crosswalk : %s", p.name)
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
        log.warning("  %d valeurs clc_ramsar_primary non convertibles en entier, ignorées.", n_invalid)
    log.info("  %d codes primary valides dérivés du crosswalk.", len(codes))
    return codes


def _resolve_offclass_codes(
    series: pd.Series,
    remap: dict[int, int | None],
    apply_remap: bool,
    primary_classes_valid: set[int],
    context_label: str,
) -> tuple[pd.Series, pd.Series]:
    """
    Résout les codes ABSENTS de primary_classes_valid (ex. codes CLC niveau 2
    à 2 chiffres : 21, 22, 31, 32, 33...) présents dans une colonne censée
    être en clc_ramsar_primary. Un tel code ne peut PAS rester tel quel --
    il est soit remappé vers un sous-code primary plausible (choix arbitraire,
    documenté dans remap), soit le point est écarté si apply_remap=False ou
    si le code n'a pas d'entrée dans remap.

    Retourne (série_résolue, masque_à_garder).
    """
    s = series.copy()
    is_offclass = ~s.isin(primary_classes_valid) & s.notna()
    n_off = int(is_offclass.sum())
    if n_off == 0:
        return s, pd.Series(True, index=s.index)

    codes_presents = sorted(s[is_offclass].dropna().unique().tolist())

    if not apply_remap:
        log.warning(
            "  [%s] %d points avec un code hors nomenclature primary %s ÉCARTÉS : "
            "APPLY_2DIGIT_REMAP=False (le crosswalk ne reconnaît pas ces codes "
            "comme des valeurs clc_ramsar_primary valides).",
            context_label, n_off, codes_presents
        )
        return s, ~is_offclass

    resolved = s.where(
        ~is_offclass,
        s.map(lambda x: remap.get(int(x), pd.NA) if pd.notna(x) else pd.NA)
    )
    non_resolus = is_offclass & resolved.isna()
    n_resolus = n_off - int(non_resolus.sum())
    log.info(
        "  [%s] %d points avec un code hors nomenclature primary %s : %d "
        "remappés vers un sous-code plausible (choix arbitraire, pas une "
        "certitude), %d écartés faute d'entrée dans remap.",
        context_label, n_off, codes_presents, n_resolus, int(non_resolus.sum())
    )
    return resolved, ~non_resolus


def diag_spatial_overlap(
    removed_points: gpd.GeoDataFrame,
    added_points: gpd.GeoDataFrame,
    other_points: gpd.GeoDataFrame,
    tile_name: str,
    buffer_m: float = 100.0,
) -> pd.DataFrame:
    """
    Diagnostic (lecture seule, ne modifie rien) : vérifie que les points
    ajoutés par le remplacement d'une tuile restent dans une emprise
    géographique plausible, et détecte d'éventuels doublons géométriques avec
    d'autres points du jeu (typiquement une tuile voisine non retouchée).

    ⚠ LIMITE IMPORTANTE : ce diagnostic n'utilise PAS la vraie géométrie
    officielle de la tuile (grille nationale des 280 tuiles) -- elle n'est
    pas disponible dans ce script. Il approxime l'emprise par l'enveloppe
    convexe des points SUPPRIMÉS (ceux qui existaient avant remplacement,
    réputés dans l'emprise d'origine), avec une marge de tolérance (buffer_m).
    Si l'expert a supprimé très peu de points d'origine (< 3, une enveloppe
    convexe n'a pas de sens), ce contrôle est ignoré. Un faux positif est
    possible si l'emprise réelle de la tuile est irrégulière ou très
    différente d'une enveloppe convexe des points existants.
    """
    rows = []
    label = f"tuile {tile_name}"

    # --- 1. Points ajoutés hors de l'emprise approximative ---
    if len(removed_points) >= 3 and len(added_points) > 0:
        emprise = removed_points.geometry.unary_union.convex_hull.buffer(buffer_m)
        hors_emprise = ~added_points.geometry.within(emprise)
        n_hors = int(hors_emprise.sum())
        if n_hors > 0:
            log.warning(
                "  [SPATIAL %s] %d/%d points ajoutés tombent HORS de l'emprise "
                "approximative de la tuile d'origine (enveloppe convexe des "
                "points supprimés + marge %.0fm). À vérifier : débordement "
                "possible sur une tuile voisine non retouchée.",
                label, n_hors, len(added_points), buffer_m
            )
        else:
            log.info("  [SPATIAL %s] Tous les points ajoutés sont dans l'emprise approximative.", label)
        rows.append({
            "tuile": tile_name, "controle": "hors_emprise_approximative",
            "n_concerne": n_hors, "n_total": len(added_points),
        })
    else:
        log.info(
            "  [SPATIAL %s] Contrôle d'emprise ignoré (%d points supprimés, "
            "insuffisant pour une enveloppe convexe de référence).",
            label, len(removed_points)
        )

    # --- 2. Doublons géométriques avec le reste du jeu (ex. tuile voisine) ---
    if len(other_points) > 0 and len(added_points) > 0:
        added_coords = set(zip(
            added_points.geometry.x.round(3), added_points.geometry.y.round(3)
        ))
        n_dup = sum(
            1 for xy in zip(other_points.geometry.x.round(3), other_points.geometry.y.round(3))
            if xy in added_coords
        )
        if n_dup > 0:
            log.warning(
                "  [SPATIAL %s] %d point(s) du reste du jeu partagent une position "
                "quasi identique (± 1mm) avec des points ajoutés par cette tuile -- "
                "doublon géométrique probable avec une autre source/tuile.",
                label, n_dup
            )
        else:
            log.info("  [SPATIAL %s] Aucun doublon géométrique détecté avec le reste du jeu.", label)
        rows.append({
            "tuile": tile_name, "controle": "doublons_geometriques",
            "n_concerne": n_dup, "n_total": len(other_points),
        })

    return pd.DataFrame(rows)


def reassign_correct_tile(
    added_points: gpd.GeoDataFrame,
    tiles_gdf: gpd.GeoDataFrame,
    tile_name: str,
    tiles_gpkg_path: str,
) -> tuple[gpd.GeoDataFrame, pd.DataFrame]:
    """
    Corrige _source_file pour les points ajoutés par une tuile validée qui,
    d'après la VRAIE géométrie officielle des tuiles (tiles_gdf, chargée
    depuis --tiles-gpkg), ne tombent pas dans la tuile qu'ils sont censés
    remplacer -- typiquement les cas signalés par diag_spatial_overlap comme
    "hors emprise approximative" (qui, elle, ne fait qu'approximer via une
    enveloppe convexe des points supprimés, cf. sa docstring).

    Appelée seulement quand diag_spatial_overlap a détecté un débordement
    (n_concerne > 0 sur le contrôle 'hors_emprise_approximative') -- la
    vérification par enveloppe convexe reste le déclencheur, cette fonction
    est la correction elle-même via la grille officielle.

    _source_file est réécrit au format 'points_unifies_tile-{id}', la même
    convention que le reste du pipeline (cf. export_unified_points_by_tile
    dans cartoMH_ref_lib.py).

    Retourne (added_points_corrigé, rapport_reassignations) -- le rapport est
    vide si aucune réassignation n'a été nécessaire.
    """
    if len(added_points) == 0:
        return added_points, pd.DataFrame()

    tid_col = None
    for k in ("ID", "id", "Id", "tile_id", "TILE_ID", "name", "NAME", "Name"):
        if k in tiles_gdf.columns:
            tid_col = k
            break
    if tid_col is None:
        log.error(
            "  [REASSIGN %s] Aucune colonne d'identifiant trouvée dans %s "
            "(cherché ID/id/tile_id/name...). Colonnes disponibles : %s -- "
            "réassignation ignorée, _source_file laissé tel quel.",
            tile_name, tiles_gpkg_path, list(tiles_gdf.columns)
        )
        return added_points, pd.DataFrame()

    pts = added_points.reset_index(drop=True).copy()
    pts["_pid_reassign"] = range(len(pts))

    j = gpd.sjoin(
        pts[["_pid_reassign", pts.geometry.name]],
        tiles_gdf[[tid_col, tiles_gdf.geometry.name]],
        how="left", predicate="within",
    )
    # Un point peut chevaucher deux tuiles adjacentes en cas de géométries qui
    # se touchent -- on garde la première correspondance (comportement
    # identique à assign_unique_tile dans cartoMH_ref_lib.py).
    j = j.drop_duplicates(subset="_pid_reassign", keep="first").set_index("_pid_reassign")[tid_col]
    # .astype(float) forcé : garantit le suffixe '.0' même si tiles_gdf a un ID
    # entier (int64) -- cohérent avec la convention _source_file existante
    # ('points_unifies_tile-206.0'), qui vient d'un pd.to_numeric ayant
    # traversé un left-join avec NaN ailleurs dans cartoMH_ref_lib.py.
    vraie_tuile_num = pd.to_numeric(j.reindex(range(len(pts))), errors="coerce").astype(float)

    # Comparaison NUMÉRIQUE, pas texte brut : _source_file existant peut être
    # formaté '206.0' (flottant, convention historique d'assign_unique_tile)
    # alors que tiles_gdf peut avoir un ID entier '206' -- une comparaison de
    # chaînes signalerait à tort CHAQUE point comme mal assigné.
    ancien_num = pd.to_numeric(
        pts["_source_file"].astype("string").str.extract(r"tile-(\d+\.?\d*)")[0],
        errors="coerce"
    )
    vraie_source_file = "points_unifies_tile-" + vraie_tuile_num.astype("string")
    ancien_source_file = pts["_source_file"].astype("string")

    mismatch = vraie_tuile_num.notna() & (vraie_tuile_num.values != ancien_num.values)
    n_mismatch = int(mismatch.sum())

    rapport = pd.DataFrame()
    if n_mismatch > 0:
        rapport = pd.DataFrame({
            "tuile_origine": tile_name,
            "ancien_source_file": ancien_source_file[mismatch].values,
            "nouveau_source_file": vraie_source_file[mismatch].values,
        })
        resume = (
            rapport.groupby(["ancien_source_file", "nouveau_source_file"])
            .size().rename("n").reset_index().to_string(index=False)
        )
        log.warning(
            "  [REASSIGN %s] %d point(s) réassigné(s) à leur vraie tuile "
            "(grille officielle %s) suite au débordement détecté :\n%s",
            tile_name, n_mismatch, Path(tiles_gpkg_path).name, resume
        )
        pts.loc[mismatch.values, "_source_file"] = vraie_source_file[mismatch].values
    else:
        log.info(
            "  [REASSIGN %s] Grille officielle confirmée : aucune réassignation nécessaire.",
            tile_name
        )

    n_hors_grille = int(vraie_tuile_num.isna().sum())
    if n_hors_grille > 0:
        log.warning(
            "  [REASSIGN %s] %d point(s) hors de toute tuile de la grille officielle "
            "-- _source_file laissé tel quel, à vérifier manuellement.",
            tile_name, n_hors_grille
        )

    pts = pts.drop(columns=["_pid_reassign"])
    return pts, rapport


def compare_and_resolve_duplicates(
    other_points: gpd.GeoDataFrame,
    added_points: gpd.GeoDataFrame,
    tile_name: str,
    label_col: str = COL_DIAG,
) -> tuple[gpd.GeoDataFrame, pd.DataFrame]:
    """
    Détecte les doublons géométriques (± 1mm, même critère que
    diag_spatial_overlap) entre other_points (le reste du jeu, hors tuile en
    cours de remplacement) et added_points (l'ajout expert de cette tuile).

    Avant toute suppression : compare le label de chaque paire en doublon
    (label_col, par défaut clc_ramsar_primary_corrected -- la colonne
    réellement utilisée pour l'entraînement) et journalise un court rapport
    (identiques vs différents, changements les plus fréquents).

    Résolution : l'ajout expert prime toujours -- le point ORIGINAL (dans
    other_points) est supprimé, l'ajout expert conservé tel quel.

    Retourne (other_points_sans_doublons, rapport_comparaison) -- le rapport
    est vide si aucun doublon n'a été trouvé.
    """
    if len(other_points) == 0 or len(added_points) == 0:
        return other_points, pd.DataFrame()

    added = added_points.copy()
    added["_xy"] = list(zip(added.geometry.x.round(3), added.geometry.y.round(3)))
    # Si l'ajout expert lui-même contient des doublons internes, garder le
    # premier -- pas le sujet ici (résolu par ailleurs), juste éviter un
    # comportement indéterminé dans le lookup ci-dessous.
    added_lookup = added.drop_duplicates(subset="_xy", keep="first").set_index("_xy")

    other = other_points.copy()
    other["_xy"] = list(zip(other.geometry.x.round(3), other.geometry.y.round(3)))

    dup_mask = other["_xy"].isin(added_lookup.index)
    n_dup = int(dup_mask.sum())

    label = f"tuile {tile_name}"
    rapport = pd.DataFrame()

    if n_dup > 0:
        dup_rows = other[dup_mask].copy()
        dup_rows["label_original"] = dup_rows[label_col] if label_col in dup_rows.columns else pd.NA
        dup_rows["label_expert"] = dup_rows["_xy"].map(added_lookup[label_col]) if label_col in added_lookup.columns else pd.NA

        n_identiques = int((dup_rows["label_original"] == dup_rows["label_expert"]).sum())
        n_differents = n_dup - n_identiques

        log.info(
            "  [DOUBLONS %s] %d doublon(s) géométrique(s) détecté(s) avec le reste du "
            "jeu : %d label (%s) identique(s), %d différent(s).",
            label, n_dup, n_identiques, label_col, n_differents
        )

        changements = (
            dup_rows[dup_rows["label_original"] != dup_rows["label_expert"]]
            .groupby(["label_original", "label_expert"], dropna=False)
            .size().rename("n").reset_index()
            .sort_values("n", ascending=False)
        )
        if not changements.empty:
            log.info(
                "  [DOUBLONS %s] Changements de label les plus fréquents "
                "(original → expert) :\n%s",
                label, changements.head(10).to_string(index=False)
            )

        rapport = dup_rows[["label_original", "label_expert"]].copy()
        rapport["tuile"] = tile_name
        rapport["identique"] = rapport["label_original"] == rapport["label_expert"]

        log.info(
            "  [DOUBLONS %s] %d point(s) original(aux) supprimé(s) -- l'ajout expert "
            "prime en cas de doublon géométrique.",
            label, n_dup
        )
        other = other[~dup_mask].copy()
    else:
        log.info("  [DOUBLONS %s] Aucun doublon géométrique à résoudre.", label)

    other = other.drop(columns=["_xy"])
    return other, rapport


def load_validated_tiles_mapping(path: str) -> list[dict]:
    """
    Charge le fichier de correspondance des tuiles validées (cf. en-tête du
    module). Accepte .csv ET .xlsx (feuille "tiles" si plusieurs feuilles,
    sinon la première). Retourne une liste de dicts prêts à l'emploi pour
    replace_tile(). Un remap_json vide/absent donne un remap {} (aucun
    remapping).
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(
            f"Fichier de correspondance des tuiles validées introuvable : {p}. "
            "Ce fichier doit lister, une ligne par tuile validée, le stem à "
            "remplacer, le fichier de remplacement, le label source, le nom "
            "d'affichage, et un remapping optionnel (cf. en-tête du module)."
        )
    if p.suffix.lower() in (".xlsx", ".xls"):
        xl = pd.ExcelFile(p)
        sheet = "tiles" if "tiles" in xl.sheet_names else xl.sheet_names[0]
        df = pd.read_excel(xl, sheet_name=sheet, dtype=str).fillna("")
    else:
        df = pd.read_csv(p, dtype=str).fillna("")
    required = {"stem_source_file", "fichier_remplacement", "source_label", "nom_tuile"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"Colonnes manquantes dans {p} : {missing}")

    tiles = []
    for _, row in df.iterrows():
        remap_raw = row.get("remap_json", "").strip()
        if remap_raw:
            try:
                remap = {int(k): v for k, v in json.loads(remap_raw).items()}
            except (json.JSONDecodeError, ValueError, AttributeError) as e:
                log.warning(
                    "  Tuile '%s' : remap_json invalide (%s) — aucun remapping appliqué.",
                    row["nom_tuile"], e
                )
                remap = {}
        else:
            remap = {}
        tiles.append({
            "stem_source_file": row["stem_source_file"].strip(),
            "fichier_remplacement": row["fichier_remplacement"].strip(),
            "source_label": row["source_label"].strip(),
            "nom_tuile": row["nom_tuile"].strip(),
            "remap": remap,
        })
    return tiles


# ─────────────────────────────────────────────────────────────────────────────
# 1. CHARGEMENT DU FICHIER FUSIONNÉ CORRIGÉ
# ─────────────────────────────────────────────────────────────────────────────

def load_corrected(path: str) -> gpd.GeoDataFrame:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Fichier corrigé introuvable : {p}")
    log.info("Chargement du fichier corrigé : %s", p.name)
    gdf = gpd.read_file(p)
    gdf = _safe_to_crs(gdf, CRS)
    log.info("  %d points chargés — colonnes : %s", len(gdf), list(gdf.columns))

    if "_source_file" not in gdf.columns:
        raise ValueError(
            "Colonne '_source_file' absente du fichier corrigé. "
            "Vérifier que correct_labels_her1_primary.py a bien été lancé "
            "avant ce script — cette colonne est produite lors du chargement des tuiles."
        )
    return gdf


# ─────────────────────────────────────────────────────────────────────────────
# 2. REMPLACEMENT D'UNE TUILE VALIDÉE (appelé en boucle depuis main())
# ─────────────────────────────────────────────────────────────────────────────

def diag_coherence_expert_vs_base(
    removed_points: gpd.GeoDataFrame,
    added_points: gpd.GeoDataFrame,
    tile_name: str,
    col: str = COL_DIAG,
) -> pd.DataFrame:
    """
    Diagnostic (lecture seule, ne modifie rien) : compare la distribution des
    classes des points de BASE supprimés pour cette tuile (removed_points,
    la classification automatique d'avant révision) à celle des points
    ajoutés par l'EXPERT (added_points), tuile par tuile.

    Différence avec compare_and_resolve_duplicates : celle-ci compare des
    PAIRES de points à la même position (doublons géométriques exacts). Ici,
    on compare deux DISTRIBUTIONS globales (histogrammes de classes), sans
    exiger de correspondance point à point -- pertinent même quand le nombre
    de points ou leur position diffère entre base et révision expert.

    Indice de recouvrement retourné en log : somme, classe par classe, du
    minimum entre le % avant et le % après (100 = distributions identiques,
    0 = disjointes). Un recouvrement faible n'est pas en soi une erreur --
    c'est un signal à vérifier avec Anis (réappréciation légitime de la
    tuile vs. incohérence à investiguer).

    Retourne un DataFrame (une ligne par classe présente avant et/ou après),
    trié par écart absolu décroissant -- vide si l'une des deux entrées est
    vide ou ne contient pas la colonne col.
    """
    cols_out = [
        "tuile", "classe", "n_avant", "pct_avant", "n_apres", "pct_apres",
        "diff_pct_points", "statut",
    ]
    if (len(removed_points) == 0 or len(added_points) == 0
            or col not in removed_points.columns or col not in added_points.columns):
        return pd.DataFrame(columns=cols_out)

    vc_avant = removed_points[col].value_counts()
    vc_apres = added_points[col].value_counts()
    n_avant, n_apres = len(removed_points), len(added_points)

    classes = sorted(
        {c for c in vc_avant.index if pd.notna(c)} | {c for c in vc_apres.index if pd.notna(c)}
    )

    rows = []
    for classe in classes:
        n_b = int(vc_avant.get(classe, 0))
        n_a = int(vc_apres.get(classe, 0))
        pct_b = round(100 * n_b / n_avant, 1) if n_avant else 0.0
        pct_a = round(100 * n_a / n_apres, 1) if n_apres else 0.0
        if n_b == 0 and n_a > 0:
            statut = "NOUVELLE_DANS_LA_TUILE"
        elif n_b > 0 and n_a == 0:
            statut = "DISPARUE_DE_LA_TUILE"
        else:
            statut = "PRESENTE_AVANT_APRES"
        rows.append({
            "tuile": tile_name, "classe": classe,
            "n_avant": n_b, "pct_avant": pct_b,
            "n_apres": n_a, "pct_apres": pct_a,
            "diff_pct_points": round(pct_a - pct_b, 1),
            "statut": statut,
        })

    diag = pd.DataFrame(rows, columns=cols_out)
    diag = diag.reindex(diag["diff_pct_points"].abs().sort_values(ascending=False).index)

    overlap = sum(min(r["pct_avant"], r["pct_apres"]) for r in rows)
    n_nouvelles = sum(1 for r in rows if r["statut"] == "NOUVELLE_DANS_LA_TUILE")
    n_disparues = sum(1 for r in rows if r["statut"] == "DISPARUE_DE_LA_TUILE")

    log.info(
        "  [COHERENCE %s] %d points base → %d points expert | recouvrement des "
        "distributions : %.0f%% (100%% = identique) | %d classe(s) nouvelle(s) "
        "dans cette tuile, %d classe(s) disparue(s).",
        tile_name, n_avant, n_apres, overlap, n_nouvelles, n_disparues
    )
    if overlap < 50:
        log.warning(
            "  [COHERENCE %s] Recouvrement FAIBLE (%.0f%%) entre la distribution de "
            "classes de BASE et celle assignée par l'EXPERT pour cette tuile -- "
            "à faire confirmer par Anis (réappréciation attendue vs. anomalie).",
            tile_name, overlap
        )

    return diag


def replace_tile(gdf_main: gpd.GeoDataFrame,
                 stem_to_remove: str,
                 gpkg_replacement: str,
                 source_label: str,
                 tile_name: str,
                 remap: dict[int, int | None],
                 gdf_baseline_original: gpd.GeoDataFrame,
                 primary_classes_valid: set[int],
                 tiles_gdf: gpd.GeoDataFrame | None = None,
                 tiles_gpkg_path: str | None = None,
                 min_samples: int = MIN_SAMPLES_DIAG) -> tuple[gpd.GeoDataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """
    Supprime les points de la tuile identifiée par stem_to_remove dans _source_file,
    puis concatène les points du fichier de remplacement.

    Si tiles_gdf est fourni et que diag_spatial_overlap détecte un débordement
    hors de l'emprise approximative, les points concernés sont réassignés à
    leur vraie tuile (grille officielle, cf. reassign_correct_tile) plutôt
    que laissés silencieusement mal étiquetés en _source_file.

    Les doublons géométriques détectés avec le reste du jeu sont résolus :
    l'ajout expert prime, l'original est supprimé (cf.
    compare_and_resolve_duplicates), après un court rapport de comparaison
    des labels.

    Retourne (gdf_résultat, diag_df, diag_spatial, diag_reassign, diag_doublons,
    diag_coherence) -- diag_coherence est le nouveau rapport de cohérence
    globale des classes base vs expert pour cette tuile (cf.
    diag_coherence_expert_vs_base), purement diagnostique.
    """
    gdf_before_step = gdf_main.copy()  # cumulé avant cette étape (avant suppression incluse)

    # Suppression
    mask_remove = gdf_main["_source_file"] == stem_to_remove
    n_remove = int(mask_remove.sum())
    removed_points_gdf = gdf_main[mask_remove].copy()  # gardé pour le diagnostic spatial

    if n_remove == 0:
        log.warning(
            "  Tuile '%s' : aucun point trouvé dans _source_file — "
            "vérifier la valeur exacte. Valeurs présentes (échantillon) : %s",
            stem_to_remove,
            gdf_main["_source_file"].unique()[:10].tolist()
        )
    else:
        log.info("  Suppression de %d points de la tuile '%s'", n_remove, stem_to_remove)
        gdf_main = gdf_main[~mask_remove].copy()

    # Chargement du remplacement
    p = Path(gpkg_replacement)
    if not p.exists():
        raise FileNotFoundError(f"Fichier de remplacement introuvable : {p}")

    log.info("  Chargement remplacement %s : %s", tile_name, p.name)
    gdf_repl = gpd.read_file(p)
    gdf_repl = _safe_to_crs(gdf_repl, CRS)
    log.info("    %d points — colonnes : %s", len(gdf_repl), list(gdf_repl.columns))

    # La colonne label dans les tuiles de remplacement s'appelle CLC_Ramsar
    if COL_CLC_TUILES not in gdf_repl.columns:
        raise ValueError(
            f"Colonne '{COL_CLC_TUILES}' absente du fichier de remplacement {p.name}. "
            f"Colonnes disponibles : {list(gdf_repl.columns)}"
        )

    gdf_repl["clc_ramsar_primary"] = pd.to_numeric(
        gdf_repl[COL_CLC_TUILES], errors="coerce"
    ).astype("Int64")

    n_invalid = gdf_repl["clc_ramsar_primary"].isna().sum()
    if n_invalid > 0:
        log.warning(
            "    %d valeurs non convertibles dans '%s' → NaN (ignorées)",
            n_invalid, COL_CLC_TUILES
        )
        gdf_repl = gdf_repl[gdf_repl["clc_ramsar_primary"].notna()].copy()

    # Résolution des codes hors nomenclature primary (2 chiffres), spécifique
    # à cette tuile -- remap vers un sous-code plausible si APPLY_2DIGIT_REMAP,
    # sinon les points concernés sont écartés (cf. _resolve_offclass_codes).
    n_avant = len(gdf_repl)
    codes_bruts = gdf_repl["clc_ramsar_primary"].copy()
    resolved, keep_mask = _resolve_offclass_codes(
        gdf_repl["clc_ramsar_primary"], remap, APPLY_2DIGIT_REMAP,
        primary_classes_valid, f"tuile {tile_name}"
    )
    gdf_repl["clc_ramsar_primary"] = resolved
    gdf_repl = gdf_repl[keep_mask].copy()
    codes_bruts = codes_bruts[keep_mask]

    if len(gdf_repl) != n_avant or (remap and APPLY_2DIGIT_REMAP):
        log.info(
            "    Tuile %s — après résolution : %d → %d points | "
            "distribution clc_ramsar_primary :\n%s",
            tile_name, n_avant, len(gdf_repl),
            gdf_repl["clc_ramsar_primary"].value_counts().sort_index().to_string()
            if len(gdf_repl) else "(vide)"
        )

    # Traçabilité : marquer les points dont le code a été remappé
    if remap and APPLY_2DIGIT_REMAP and len(gdf_repl):
        codes_remappes = set(remap.keys()) - {k for k, v in remap.items() if v is None}
        gdf_repl["correction_appliquee"] = codes_bruts.apply(
            lambda x: f"remap_tile_{tile_name}_{int(x)}_to_{remap.get(int(x), int(x))}"
            if pd.notna(x) and int(x) in codes_remappes else ""
        )

    gdf_repl = _align_to_schema(gdf_repl, source_label, stem_to_remove)
    log.info("    → %d points après nettoyage et alignement", len(gdf_repl))

    # Diagnostic classes nouvelles/rares imputable spécifiquement à cette tuile
    diag_df = _diag_step_classes(
        gdf_before_step=gdf_before_step,
        gdf_added=gdf_repl,
        gdf_baseline_original=gdf_baseline_original,
        step_label=tile_name,
        min_samples=min_samples,
    )

    # Diagnostic de cohérence : distribution des classes de base (points
    # supprimés) vs distribution assignée par l'expert (points ajoutés),
    # pour CETTE tuile spécifiquement. Purement diagnostique -- ne modifie ni
    # ne filtre gdf_repl.
    diag_coherence = diag_coherence_expert_vs_base(
        removed_points=removed_points_gdf,
        added_points=gdf_repl,
        tile_name=tile_name,
    )

    # Diagnostic spatial : emprise + doublons géométriques (cf. discussion) --
    # INCHANGÉ, reste purement diagnostique (lecture seule).
    diag_spatial = diag_spatial_overlap(
        removed_points=removed_points_gdf,
        added_points=gdf_repl,
        other_points=gdf_main,  # le reste du jeu, hors cette tuile
        tile_name=tile_name,
    )

    # Réassignation à la vraie tuile (grille officielle) si diag_spatial_overlap
    # a détecté un débordement hors de l'emprise approximative.
    diag_reassign = pd.DataFrame()
    n_hors = diag_spatial.loc[
        diag_spatial["controle"] == "hors_emprise_approximative", "n_concerne"
    ]
    if tiles_gdf is not None and len(n_hors) > 0 and int(n_hors.iloc[0]) > 0:
        gdf_repl, diag_reassign = reassign_correct_tile(gdf_repl, tiles_gdf, tile_name, tiles_gpkg_path or "")
    elif tiles_gdf is None:
        log.info(
            "  [REASSIGN %s] tiles_gdf non fourni -- réassignation à la vraie "
            "tuile ignorée (seul le diagnostic par enveloppe convexe s'applique).",
            tile_name
        )

    # Résolution des doublons géométriques : l'ajout expert prime, l'original
    # est supprimé -- avec rapport de comparaison des labels AVANT résolution.
    gdf_main, diag_doublons = compare_and_resolve_duplicates(gdf_main, gdf_repl, tile_name)

    result = pd.concat([gdf_main, gdf_repl], ignore_index=True)
    result = gpd.GeoDataFrame(result, geometry="geometry", crs=f"EPSG:{CRS}")
    log.info(
        "  Tuile %s remplacée : %d supprimés → %d ajoutés | total : %d",
        tile_name, n_remove, len(gdf_repl), len(result)
    )
    return result, diag_df, diag_spatial, diag_reassign, diag_doublons, diag_coherence


def process_all_validated_tiles(
    gdf: gpd.GeoDataFrame,
    tiles_dir: str,
    mapping_path: str,
    gdf_baseline_original: gpd.GeoDataFrame,
    primary_classes_valid: set[int],
    tiles_gpkg_path: str | None = None,
    min_samples: int = MIN_SAMPLES_DIAG,
) -> tuple[gpd.GeoDataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, list[dict]]:
    """
    Boucle générique sur TOUTES les tuiles validées listées dans le fichier
    de correspondance -- remplace le traitement en dur tuile par tuile.
    Conçu pour monter en charge de 2 à 280 tuiles sans modification du script.

    Une tuile dont le fichier de remplacement est introuvable est SAUTÉE
    (erreur loggée), pas fatale pour les autres -- important quand le nombre
    de tuiles grandit.

    tiles_gpkg_path : grille officielle des tuiles, chargée UNE SEULE FOIS ici
    (pas à chaque tuile) et transmise à replace_tile pour la réassignation
    en cas de débordement. None désactive la réassignation (diagnostic par
    enveloppe convexe seul, comportement antérieur).

    IMPORTANT : cette fonction doit être appelée APRÈS integrate_ofb dans
    main() -- pas avant -- pour que les quadrats OFB fassent partie du
    "reste du jeu" vu par le dédoublonnage géométrique de chaque tuile
    (cf. compare_and_resolve_duplicates, docstring du module).

    Retourne (gdf_résultat, diag_concat, diag_spatial_concat, diag_reassign_concat,
    diag_doublons_concat, diag_coherence_concat, echecs) où echecs liste les
    tuiles n'ayant pas pu être traitées.
    """
    tiles = load_validated_tiles_mapping(mapping_path)
    n_total = len(tiles)
    log.info("=== %d tuile(s) validée(s) à traiter (depuis %s) ===", n_total, mapping_path)

    tiles_gdf = None
    if tiles_gpkg_path:
        p = Path(tiles_gpkg_path)
        if p.exists():
            tiles_gdf = gpd.read_file(p)
            tiles_gdf = _safe_to_crs(tiles_gdf, CRS)
            log.info(
                "Grille officielle des tuiles chargée : %s (%d tuiles, colonnes : %s)",
                p.name, len(tiles_gdf), list(tiles_gdf.columns)
            )
        else:
            log.error(
                "Grille officielle des tuiles introuvable : %s -- réassignation "
                "sur débordement désactivée pour ce run (diagnostic par enveloppe "
                "convexe seul, comportement antérieur).",
                p
            )

    diag_parts: list[pd.DataFrame] = []
    diag_spatial_parts: list[pd.DataFrame] = []
    diag_reassign_parts: list[pd.DataFrame] = []
    diag_doublons_parts: list[pd.DataFrame] = []
    diag_coherence_parts: list[pd.DataFrame] = []
    echecs: list[dict] = []

    for i, tile in enumerate(tiles, start=1):
        nom = tile["nom_tuile"]
        log.info("\n--- Tuile validée %d/%d : %s ---", i, n_total, nom)

        repl_path = str(Path(tiles_dir) / tile["fichier_remplacement"])
        try:
            gdf, diag_tile, diag_spatial_tile, diag_reassign_tile, diag_doublons_tile, diag_coherence_tile = replace_tile(
                gdf,
                stem_to_remove   = tile["stem_source_file"],
                gpkg_replacement = repl_path,
                source_label     = tile["source_label"],
                tile_name        = nom,
                remap            = tile["remap"],
                gdf_baseline_original = gdf_baseline_original,
                primary_classes_valid = primary_classes_valid,
                tiles_gdf        = tiles_gdf,
                tiles_gpkg_path  = tiles_gpkg_path,
                min_samples      = min_samples,
            )
            diag_parts.append(diag_tile)
            diag_spatial_parts.append(diag_spatial_tile)
            diag_reassign_parts.append(diag_reassign_tile)
            diag_doublons_parts.append(diag_doublons_tile)
            diag_coherence_parts.append(diag_coherence_tile)
            log.info("--- Tuile %d/%d (%s) : OK ---", i, n_total, nom)
        except FileNotFoundError as e:
            log.error("--- Tuile %d/%d (%s) : ÉCHEC — %s ---", i, n_total, nom, e)
            echecs.append({"nom_tuile": nom, "erreur": str(e)})
        except Exception as e:
            log.error("--- Tuile %d/%d (%s) : ÉCHEC INATTENDU — %s ---", i, n_total, nom, e)
            echecs.append({"nom_tuile": nom, "erreur": str(e)})

    n_ok = n_total - len(echecs)
    log.info(
        "\n=== Tuiles validées traitées : %d/%d réussies, %d échouées ===",
        n_ok, n_total, len(echecs)
    )
    if echecs:
        log.warning("Tuiles en échec : %s", [e["nom_tuile"] for e in echecs])

    diag_concat = pd.concat(diag_parts, ignore_index=True) if diag_parts else pd.DataFrame()
    diag_spatial_concat = pd.concat(diag_spatial_parts, ignore_index=True) if diag_spatial_parts else pd.DataFrame()
    diag_reassign_concat = pd.concat(diag_reassign_parts, ignore_index=True) if diag_reassign_parts else pd.DataFrame()
    diag_doublons_concat = pd.concat(diag_doublons_parts, ignore_index=True) if diag_doublons_parts else pd.DataFrame()
    diag_coherence_concat = pd.concat(diag_coherence_parts, ignore_index=True) if diag_coherence_parts else pd.DataFrame()
    return (gdf, diag_concat, diag_spatial_concat, diag_reassign_concat,
            diag_doublons_concat, diag_coherence_concat, echecs)


# ─────────────────────────────────────────────────────────────────────────────
# 3. INTÉGRATION DES QUADRATS OFB
# ─────────────────────────────────────────────────────────────────────────────

def integrate_ofb(gdf_main: gpd.GeoDataFrame, shp_path: str,
                  gdf_baseline_original: gpd.GeoDataFrame,
                  primary_classes_valid: set[int],
                  min_samples: int = MIN_SAMPLES_DIAG) -> tuple[gpd.GeoDataFrame, pd.DataFrame]:
    """
    Charge les quadrats OFB, applique la table OFB_TO_CLC,
    écarte les codes non mappables, aligne le schéma, concatène.

    Retourne (gdf_résultat, diag_df) -- diag_df est le diagnostic classes
    nouvelles/rares imputable spécifiquement à l'OFB.
    """
    gdf_before_step = gdf_main.copy()

    p = Path(shp_path)
    if not p.exists():
        raise FileNotFoundError(f"Shapefile OFB introuvable : {p}")

    log.info("Chargement quadrats OFB : %s", p.name)
    gdf_ofb = gpd.read_file(p)
    gdf_ofb = _safe_to_crs(gdf_ofb, CRS)
    log.info("  %d quadrats — colonnes : %s", len(gdf_ofb), list(gdf_ofb.columns))

    if COL_OFB_LULC not in gdf_ofb.columns:
        raise ValueError(
            f"Colonne '{COL_OFB_LULC}' absente du shapefile OFB. "
            f"Colonnes disponibles : {list(gdf_ofb.columns)}"
        )

    gdf_ofb[COL_OFB_LULC] = pd.to_numeric(
        gdf_ofb[COL_OFB_LULC], errors="coerce"
    ).astype("Int64")

    # Distribution des codes avant remapping
    log.info(
        "  Distribution LULC_Obs avant remapping :\n%s",
        gdf_ofb[COL_OFB_LULC].value_counts().sort_index().to_string()
    )

    # Appliquer la table de correspondance. Les codes du fallback 2-chiffres
    # (OFB_TO_CLC_2DIGIT_FALLBACK) sont gardés tels quels ici -- ils seront
    # résolus juste après par _resolve_offclass_codes, pas confondus avec les
    # codes réellement inconnus (absents des deux tables).
    _fallback_keys = set(OFB_TO_CLC_2DIGIT_FALLBACK.keys())

    def _initial_map(x):
        if pd.isna(x):
            return pd.NA
        xi = int(x)
        if xi in OFB_TO_CLC:
            return OFB_TO_CLC[xi]
        if xi in _fallback_keys:
            return xi  # code brut, résolu juste après
        return -1  # réellement inconnu (absent des deux tables)

    gdf_ofb["clc_ramsar_primary"] = gdf_ofb[COL_OFB_LULC].map(_initial_map)

    # Codes réellement inconnus (absents de OFB_TO_CLC ET du fallback 2-chiffres)
    unknown_mask = gdf_ofb["clc_ramsar_primary"] == -1
    if unknown_mask.any():
        unknown_codes = gdf_ofb.loc[unknown_mask, COL_OFB_LULC].value_counts()
        log.warning(
            "  %d quadrats avec code LULC_Obs inconnu (absent de la table ET du "
            "fallback 2-chiffres) → écartés :\n%s",
            unknown_mask.sum(), unknown_codes.to_string()
        )
    gdf_ofb = gdf_ofb[gdf_ofb["clc_ramsar_primary"] != -1].copy()

    # Résolution des codes du fallback 2-chiffres (21, 22, 31, 32, 33...) --
    # remap si APPLY_2DIGIT_REMAP, sinon ces points sont écartés.
    resolved, keep_mask = _resolve_offclass_codes(
        gdf_ofb["clc_ramsar_primary"], OFB_TO_CLC_2DIGIT_FALLBACK, APPLY_2DIGIT_REMAP,
        primary_classes_valid, "OFB"
    )
    gdf_ofb["clc_ramsar_primary"] = resolved
    gdf_ofb = gdf_ofb[keep_mask].copy()

    # Codes écartés volontairement (None dans OFB_TO_CLC)
    ecartes_mask = gdf_ofb["clc_ramsar_primary"].isna()
    if ecartes_mask.any():
        ecartes_codes = gdf_ofb.loc[ecartes_mask, COL_OFB_LULC].value_counts()
        log.info(
            "  %d quadrats écartés (urbain/artificiel/rare) :\n%s",
            ecartes_mask.sum(), ecartes_codes.to_string()
        )
    gdf_ofb = gdf_ofb[~ecartes_mask].copy()

    gdf_ofb["clc_ramsar_primary"] = gdf_ofb["clc_ramsar_primary"].astype("Int64")

    # Distribution après remapping
    log.info(
        "  Distribution clc_ramsar_primary après remapping :\n%s",
        gdf_ofb["clc_ramsar_primary"].value_counts().sort_index().to_string()
    )

    gdf_ofb = _align_to_schema(gdf_ofb, "ofb_quadrats", "ofb_quadrats_validation")

    # Diagnostic classes nouvelles/rares imputable spécifiquement à l'OFB
    diag_df = _diag_step_classes(
        gdf_before_step=gdf_before_step,
        gdf_added=gdf_ofb,
        gdf_baseline_original=gdf_baseline_original,
        step_label="OFB_quadrats",
        min_samples=min_samples,
    )

    result = pd.concat([gdf_main, gdf_ofb], ignore_index=True)
    result = gpd.GeoDataFrame(result, geometry="geometry", crs=f"EPSG:{CRS}")
    log.info(
        "  OFB intégrés : %d quadrats ajoutés | total : %d",
        len(gdf_ofb), len(result)
    )
    return result, diag_df


# ─────────────────────────────────────────────────────────────────────────────
# 4. RAPPORTS
# ─────────────────────────────────────────────────────────────────────────────

def generate_report(gdf_before: gpd.GeoDataFrame,
                    gdf_after: gpd.GeoDataFrame) -> None:
    print("\n" + "=" * 70)
    print("RAPPORT PATCH POST-CORRECTION")
    print("=" * 70)

    print(f"\nPoints avant patch : {len(gdf_before):>10}")
    print(f"Points après patch : {len(gdf_after):>10}")
    print(f"Différence         : {len(gdf_after) - len(gdf_before):>+10}")

    print("\n--- Distribution par source ---")
    print(gdf_after["source"].value_counts().to_string())

    print("\n--- Distribution clc_ramsar_primary_corrected ---")
    dist = gdf_after["clc_ramsar_primary_corrected"].value_counts().sort_index()
    print(dist.to_string())

    # Classes absentes des 51 primary + 521
    PRIMARY_CLASSES = {
        111, 112, 121, 122, 123, 124, 131, 1311, 132, 133,
        211, 213, 221, 222, 223, 231, 2313, 242, 243, 244,
        311, 3112, 312, 313, 321, 322, 323, 324, 3241,
        331, 3311, 332, 3321, 333, 334, 335,
        411, 4111, 4119, 412, 4121, 4122, 4123, 421, 422, 423, 521,
        511, 5113, 5114, 512, 523,
    }
    present = set(gdf_after["clc_ramsar_primary_corrected"].dropna().astype(int).unique())
    absentes = PRIMARY_CLASSES - present
    if absentes:
        print(f"\n--- Classes primary absentes ({len(absentes)}) ---")
        print(sorted(absentes))

    print("\n--- _source_file : tuiles présentes ---")
    print(gdf_after["_source_file"].value_counts().to_string())

    print("=" * 70 + "\n")


def generate_diag_report(diag_all: pd.DataFrame, min_samples: int, echecs: list[dict]) -> None:
    """
    Synthèse inter-étapes du diagnostic classes nouvelles/rares : utile quand
    une même classe est touchée par plusieurs étapes (ex. introduite par une
    tuile ET par l'OFB) -- chaque ligne de diag_all reste imputable à une
    seule étape, mais ce résumé permet de voir les recoupements.

    Rappel de la limite du diagnostic (cf. en-tête du module et
    _diag_step_classes) : "RARE_APRES_CETTE_ETAPE" ne prouve pas que l'étape
    a causé la rareté, seulement qu'elle y contribue sans la résoudre.
    """
    if echecs:
        print("\n" + "!" * 70)
        print(f"ATTENTION : {len(echecs)} tuile(s) validée(s) N'ONT PAS PU être traitées :")
        for e in echecs:
            print(f"  - {e['nom_tuile']} : {e['erreur']}")
        print("!" * 70 + "\n")

    if diag_all.empty:
        log.info("Aucune classe nouvelle ni rendue rare par l'ensemble du patch.")
        return

    print("\n" + "=" * 70)
    print(f"DIAGNOSTIC CLASSES NOUVELLES/RARES INTRODUITES PAR LE PATCH (seuil={min_samples})")
    print("Rappel : 'RARE_APRES_CETTE_ETAPE' ne signifie pas que l'étape a CAUSÉ la")
    print("rareté, seulement qu'elle reste sous le seuil après son passage.")
    print("=" * 70)
    print(diag_all.sort_values(["classe", "etape"]).to_string(index=False))

    classes_multi_etapes = (
        diag_all.groupby("classe")["etape"].nunique()
        .loc[lambda s: s > 1]
    )
    if not classes_multi_etapes.empty:
        print(f"\n--- Classes touchées par PLUSIEURS étapes ({len(classes_multi_etapes)}) ---")
        for classe in classes_multi_etapes.index:
            sous = diag_all[diag_all["classe"] == classe]
            print(f"  Classe {classe} : "
                  f"{', '.join(f'{r.etape} (+{r.effectif_ajoute_par_etape})' for r in sous.itertuples())}")
    print("=" * 70 + "\n")


# ─────────────────────────────────────────────────────────────────────────────
# 5. EXPORT
# ─────────────────────────────────────────────────────────────────────────────

def save_output(gdf: gpd.GeoDataFrame, out_gpkg: str, out_csv: str) -> None:
    # S'assurer que le dossier de sortie existe
    Path(out_gpkg).parent.mkdir(parents=True, exist_ok=True)

    # GPKG complet avec géométrie
    gdf.to_file(out_gpkg, driver="GPKG")
    log.info("GPKG exporté : %s  (%d entités)", out_gpkg, len(gdf))

    # CSV sans géométrie pour les étapes suivantes (sampling, isolation forest)
    df_out = gdf.drop(columns=["geometry"], errors="ignore")
    df_out.to_csv(out_csv, index=False)
    log.info("CSV exporté  : %s  (%d lignes)", out_csv, len(df_out))


def save_diag(diag_all: pd.DataFrame, out_gpkg: str) -> None:
    if diag_all.empty:
        return
    diag_path = str(Path(out_gpkg).with_name("diag_classes_nouvelles_rares_patch.csv"))
    diag_all.to_csv(diag_path, index=False)
    log.info("Diagnostic classes nouvelles/rares écrit : %s (%d lignes)", diag_path, len(diag_all))


def save_diag_spatial(diag_spatial: pd.DataFrame, out_gpkg: str) -> None:
    if diag_spatial.empty:
        return
    diag_path = str(Path(out_gpkg).with_name("diag_spatial_overlap_patch.csv"))
    diag_spatial.to_csv(diag_path, index=False)
    log.info("Diagnostic spatial (emprise/doublons) écrit : %s (%d lignes)", diag_path, len(diag_spatial))


def save_diag_reassign(diag_reassign: pd.DataFrame, out_gpkg: str) -> None:
    if diag_reassign.empty:
        log.info("Aucune réassignation de tuile n'a été nécessaire -- pas de rapport à écrire.")
        return
    diag_path = str(Path(out_gpkg).with_name("diag_reassign_tuiles_patch.csv"))
    diag_reassign.to_csv(diag_path, index=False)
    log.info("Rapport de réassignation des tuiles (grille officielle) écrit : %s (%d lignes)",
              diag_path, len(diag_reassign))


def save_diag_doublons(diag_doublons: pd.DataFrame, out_gpkg: str) -> None:
    if diag_doublons.empty:
        log.info("Aucun doublon géométrique n'a été résolu -- pas de rapport à écrire.")
        return
    diag_path = str(Path(out_gpkg).with_name("diag_doublons_geometriques_patch.csv"))
    diag_doublons.to_csv(diag_path, index=False)
    n_diff = int((~diag_doublons["identique"]).sum())
    log.info(
        "Rapport de comparaison des doublons géométriques écrit : %s (%d lignes, "
        "dont %d avec un label différent entre original et ajout expert).",
        diag_path, len(diag_doublons), n_diff
    )


def save_diag_coherence(diag_coherence: pd.DataFrame, out_gpkg: str) -> None:
    if diag_coherence.empty:
        log.info("Diagnostic de cohérence expert vs base vide -- pas de rapport à écrire.")
        return
    diag_path = str(Path(out_gpkg).with_name("diag_coherence_expert_vs_base_patch.csv"))
    diag_coherence.to_csv(diag_path, index=False)

    # Petit résumé console : une ligne par tuile avec son indice de
    # recouvrement global (somme des minimums pct_avant/pct_apres par classe).
    # Boucle explicite plutôt que groupby.apply -- évite toute dépendance à
    # une version récente de pandas (include_groups n'existe qu'à partir de 2.2).
    resume_rows = []
    for tuile, d in diag_coherence.groupby("tuile"):
        resume_rows.append({
            "tuile": tuile,
            "recouvrement_pct": round(d[["pct_avant", "pct_apres"]].min(axis=1).sum(), 0),
            "n_classes_nouvelles": int((d["statut"] == "NOUVELLE_DANS_LA_TUILE").sum()),
            "n_classes_disparues": int((d["statut"] == "DISPARUE_DE_LA_TUILE").sum()),
        })
    resume = pd.DataFrame(resume_rows).set_index("tuile").sort_values("recouvrement_pct")
    log.info(
        "Rapport de cohérence expert vs base écrit : %s (%d lignes, %d tuile(s)) :\n%s",
        diag_path, len(diag_coherence), diag_coherence["tuile"].nunique(),
        resume.to_string()
    )
    tuiles_a_verifier = resume[resume["recouvrement_pct"] < 50]
    if not tuiles_a_verifier.empty:
        log.warning(
            "  ⚠ %d tuile(s) avec un recouvrement expert/base FAIBLE (<50%%), à "
            "faire confirmer par Anis : %s",
            len(tuiles_a_verifier), tuiles_a_verifier.index.tolist()
        )


def save_diag_labels_invalides(diag_labels_invalides: pd.DataFrame, out_gpkg: str) -> None:
    if diag_labels_invalides.empty:
        log.info("Aucun label invalide/vide détecté au chargement -- pas de rapport à écrire.")
        return
    diag_path = str(Path(out_gpkg).with_name("diag_labels_invalides_avant_patch.csv"))
    diag_labels_invalides.to_csv(diag_path, index=False)
    log.info(
        "Rapport des labels invalides/vides écartés au chargement écrit : %s "
        "(%d code(s) distinct(s), %d points au total) :\n%s",
        diag_path, len(diag_labels_invalides),
        int(diag_labels_invalides["n_points"].sum()),
        diag_labels_invalides.to_string(index=False)
    )


# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────

def main() -> None:
    args = build_parser().parse_args()

    input_gpkg = args.input_gpkg
    output_gpkg = args.output_gpkg
    output_csv = args.output_csv
    validated_tiles_dir = args.validated_tiles_dir
    validated_tiles_mapping = args.validated_tiles_mapping or str(
        Path(validated_tiles_dir) / "tiles_validees_mapping.csv"
    )
    ofb_shp = args.ofb_shp
    crosswalk_path = args.crosswalk_path
    tiles_gpkg = args.tiles_gpkg
    min_samples_diag = args.min_samples_diag

    # Log sauvegardé sur disque, en plus de la console -- même dossier que la
    # sortie, daté pour ne jamais écraser un run précédent.
    Path(output_gpkg).parent.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = str(Path(output_gpkg).with_name(f"patch_post_correction_{timestamp}.log"))
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s"))
    logging.getLogger().addHandler(file_handler)
    log.info("Log de ce run également sauvegardé dans : %s", log_path)

    log.info("=" * 60)
    log.info("  patch_post_correction.py")
    log.info("  Pipeline : correct_labels → PATCH → sampling")
    log.info("=" * 60 + "\n")

    # 0. Nomenclature primary valide, dérivée du crosswalk (plus de liste en dur)
    primary_classes_valid = load_primary_classes_from_crosswalk(crosswalk_path, CROSSWALK_SHEET)
    primary_classes_valid |= EXTRA_VALID_PRIMARY_CLASSES
    log.info(
        "  + %d classe(s) valide(s) additionnelle(s) non dérivable(s) du crosswalk EUNIS : %s",
        len(EXTRA_VALID_PRIMARY_CLASSES), sorted(EXTRA_VALID_PRIMARY_CLASSES)
    )

    # 1. Chargement du fichier fusionné corrigé
    gdf = load_corrected(input_gpkg)

    # --- Filet de sécurité : classes devenues invalides en amont ---
    # primary_classes_valid vient d'être dérivé du crosswalk ACTUEL (étape 0),
    # qui peut avoir évolué depuis que ce fichier d'entrée a été produit par
    # correct_labels_her1 (ex. 141 exclu, 4231 fusionné dans 423 -- cf.
    # discussion 2026-09-23). Le fichier d'entrée n'est PAS régénéré à chaque
    # changement de crosswalk : sans ce filtre, un point déjà labellisé avec
    # un code devenu invalide (ou vide, cf. bug connu de
    # filter_classes_with_report qui ne retire pas les labels vides à
    # l'étape 2) traverserait ce script sans être ni corrigé ni signalé.
    mask_invalid = (
        ~gdf[COL_DIAG].astype("string").fillna("").replace("", pd.NA)
        .map(lambda x: int(float(x)) if pd.notna(x) else None)
        .isin(primary_classes_valid)
    ) | gdf[COL_DIAG].isna()
    n_invalid = int(mask_invalid.sum())
    diag_labels_invalides = pd.DataFrame(columns=["code_invalide", "n_points"])
    if n_invalid > 0:
        codes_bruts = (
            gdf.loc[mask_invalid, COL_DIAG].fillna("(vide)").astype(str)
            .str.strip().replace("", "(vide)")
        )
        vc_invalides = codes_bruts.value_counts()
        diag_labels_invalides = (
            vc_invalides.rename("n_points").rename_axis("code_invalide")
            .reset_index().sort_values("n_points", ascending=False)
        )
        log.warning(
            "  %d points avec un %s invalide/vide au regard du crosswalk ACTUEL "
            "(hérité d'un run antérieur à un changement de nomenclature, ex. 141 "
            "exclu ou 4231 fusionné dans 423) -- écartés avant tout traitement "
            "ultérieur, détail complet dans diag_labels_invalides_avant_patch.csv :\n%s",
            n_invalid, COL_DIAG, diag_labels_invalides.head(15).to_string(index=False)
        )
        gdf = gdf[~mask_invalid].copy()
    else:
        log.info("  Aucun point avec un %s invalide au regard du crosswalk actuel.", COL_DIAG)

    gdf_before = gdf.copy()          # état AVANT tout patch (baseline pour le diagnostic)

    # 2. Intégration des quadrats OFB -- EN PREMIER (avant le remplacement des
    # tuiles expert). Raison : le dédoublonnage géométrique de chaque tuile
    # (compare_and_resolve_duplicates, dans replace_tile) ne compare l'ajout
    # expert qu'au "reste du jeu" TEL QU'IL EXISTE au moment de son exécution.
    # Si l'OFB était intégré après (comme dans les versions précédentes), un
    # quadrat OFB superposé à un point d'une tuile validée ne serait jamais
    # comparé ni dédoublonné. En l'intégrant ici, l'OFB fait partie du "reste
    # du jeu" vu par CHAQUE tuile traitée à l'étape 3.
    log.info("\n=== Intégration quadrats OFB ===")
    gdf, diag_ofb = integrate_ofb(
        gdf, ofb_shp,
        gdf_baseline_original=gdf_before,
        primary_classes_valid=primary_classes_valid,
        min_samples=min_samples_diag,
    )

    # 3. Remplacement de TOUTES les tuiles validées (boucle générique, 2 à 280
    # tuiles) -- mécanique de remplacement elle-même INCHANGÉE (suppression
    # totale des points _source_file, résolution des doublons géométriques
    # avec priorité systématique à l'expert, réassignation à la grille
    # officielle en cas de débordement). Seul le fait que l'OFB soit déjà
    # intégré à gdf change par rapport aux versions précédentes.
    log.info("\n=== Remplacement des tuiles validées à dire d'expert ===")
    gdf, diag_tuiles, diag_spatial_tuiles, diag_reassign, diag_doublons, diag_coherence, echecs = process_all_validated_tiles(
        gdf,
        tiles_dir=validated_tiles_dir,
        mapping_path=validated_tiles_mapping,
        gdf_baseline_original=gdf_before,
        primary_classes_valid=primary_classes_valid,
        tiles_gpkg_path=tiles_gpkg,
        min_samples=min_samples_diag,
    )

    # 4. Rapports
    generate_report(gdf_before, gdf)
    diag_all = pd.concat([diag_tuiles, diag_ofb], ignore_index=True)
    generate_diag_report(diag_all, min_samples_diag, echecs)

    # 5. Export
    log.info("\n=== Export ===")
    save_output(gdf, output_gpkg, output_csv)
    save_diag(diag_all, output_gpkg)
    save_diag_spatial(diag_spatial_tuiles, output_gpkg)
    save_diag_reassign(diag_reassign, output_gpkg)
    save_diag_doublons(diag_doublons, output_gpkg)
    save_diag_coherence(diag_coherence, output_gpkg)
    save_diag_labels_invalides(diag_labels_invalides, output_gpkg)

    log.info("\n=== Terminé — fichier prêt pour le sampling ===")
    if echecs:
        log.warning("Rappel : %d tuile(s) validée(s) n'ont PAS été intégrées (cf. rapport ci-dessus).", len(echecs))


if __name__ == "__main__":
    main()
