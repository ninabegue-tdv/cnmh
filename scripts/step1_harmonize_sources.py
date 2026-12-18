# -*- coding: utf-8 -*-
"""
ÉTAPE 1 — Homogénéisation des sources vers EUNIS niv1/niv2/niv3
==================================================================

Reprend, à l'identique, la logique déjà testée (désormais dans
cartoMH_ref_lib.py, qui remplace VF_traitement_points_v20260319_clc_primary.py)
pour les sources suivantes :
    - INPN polygones
    - INPN-IFN (points)
    - CBN (points)
    - RPG
    - BD TOPO (Vigne/Verger)

NE TRAITE PAS l'INPe : cette source ne passe jamais par une étape EUNIS
(elle attribue clc_ramsar_primary nativement, cf. load_inpe_clc_native
dans le script original), donc elle n'a pas sa place dans une étape
d'"homogénéisation vers EUNIS". Elle est intégrée à l'étape 2.

SORTIE :
    - <out_dir>/unified_niv3_pre_crosswalk.parquet
        Le jeu unifié, AVANT toute conversion CLC-Ramsar.
        Colonnes conservées : source, niv1, niv2, niv3, geometry
        (+ toute colonne technique utile à l'étape 2, cf. KEEP_COLS ci-dessous)
    - <out_dir>/unified_niv3_pre_crosswalk.gpkg
        Même contenu, pour inspection QGIS.
    - Les rapports par source (report_eunis_ALL_<source>.csv) et le rapport
      unifié avant filtre (report_eunis_ALL_unified_BEFORE_MIN_SAMPLES.csv)
      sont produits exactement comme avant — c'est CE rapport unifié qui sert
      ensuite d'entrée à l'étape 3 (construction du crosswalk).

Ce script ne fait AUCUN filtre de classes minoritaires (min_samples) et
n'assigne aucune tuile : ces opérations dépendent du jeu final après
CLC-Ramsar (cf. discussion — label_col_filter peut être clc_ramsar_primary),
elles sont donc repoussées à l'étape 2.

USAGE :
    python step1_harmonize_sources.py --wd /path/to/ech_de_ref --all
    (mêmes flags que l'ancien script : --polygones, --points-inpn-ifn,
     --points-cbn, --rpg, --bdtopo-veg, --points-only, --out-dir, etc.
     PAS de --inpe ici : il n'existe plus dans ce script, cf. étape 2.)

NOTE DE PUBLICATION (dépôt public) :
    Les chemins locaux (lettres de lecteur D:/E:/G:, dossiers internes TdV)
    ont été retirés du code et remplacés par des arguments de ligne de
    commande ou des entrées du catalogue Excel (ech_de_ref_catalog_centralise.xlsx,
    non fourni dans ce dépôt — données soumises à leurs propres licences).
"""

from __future__ import annotations
import sys
import logging
import argparse
from pathlib import Path

# ---------------------------------------------------------------------------
# Import depuis cartoMH_ref_lib.py — remplace VF_traitement_points_v20260319_
# clc_primary.py, qui n'est plus utilisé par ce workflow. Adapter LIB_DIR si
# ce fichier n'est pas dans le même dossier que cartoMH_ref_lib.py.
# ---------------------------------------------------------------------------
LIB_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LIB_DIR))

from cartoMH_ref_lib import (  # noqa: E402
    setup_logging,
    load_catalog_xlsx,
    resolve_out_dir,
    read_tiles_from_catalog,          # noqa: F401  (chargé ici pour cohérence de log, pas utilisé)
    load_gayet_filters_excel,
    load_eunis_stability_index,
    read_vector,
    safe_to_crs,
    merge_on_key,
    polygons_to_points,
    polygons_only_to_points_if_needed,
    apply_inpn_typo_crosswalk,
    clean_to_valid_eunis_niv3,
    _filter_by_year,
    _filter_by_year_eunis_aware,
    apply_niv3_exclude,
    summarize_niv3_with_components,
    lecture_pts_from_catalog,
    convert_eunis_2022_to_2012,
    _looks_like_eunis2012,
    clean_to_valid_eunis_niv3_with_promotion,
    diag_multi_code_cells,
    load_rpg_eunis_mapping_from_excel,
    apply_eunis_mapping_to_rpg,
    compute_min_frac_rpg,
    stratified_keep_minority,
    _read_bdtopo_veg_filtered,
    _add_eunis_columns,
    resolve_multi_label,
    unify_points_sources,
    _make_geom_id,
    log_gdf,
    ensure_dir,
    append_manifest,
    load_med_eunis_crosswalk,
)

# Colonnes à conserver dans l'export intermédiaire (au-delà de la géométrie).
# On garde tout ce dont l'étape 2 pourrait avoir besoin en traçabilité.
KEEP_COLS = ["source", "niv1", "niv2", "niv3", "EUNIS_CODE"]

# ─────────────────────────────────────────────────────────────────────────────
# INPN HABITATS — DEMANDE 4348 (nouvelle source, équivalente à INPN-IFN dans
# son rôle mais avec un prétraitement différent : multi-nomenclature).
# ─────────────────────────────────────────────────────────────────────────────

# Valeur de repli SEULEMENT (cf. note de publication) : si le catalogue
# contient une ligne type="demande_4348", c'est cat["demande4348_path"] qui
# est utilisé en priorité (cf. plus bas dans main()). Ce repli attend un
# dossier fourni via --demande-4348-dir ; laissé vide par défaut.
DEMANDE4348_FALLBACK_DIR: str | None = None

# "points" ou "poly" -- choix du fichier à utiliser. Le fichier points évite une
# conversion polygone->point supplémentaire (plus simple) ; passer à "poly" si
# tu préfères repartir de la géométrie surfacique (points_only s'applique alors).
DEMANDE4348_GEOM = "points"

def _demande4348_fallback_path() -> str | None:
    if not DEMANDE4348_FALLBACK_DIR:
        return None
    fname = "inpn_habitats_points.shp" if DEMANDE4348_GEOM == "points" else "inpn_habitats_poly.shp"
    return str(Path(DEMANDE4348_FALLBACK_DIR) / fname)

# Nomenclatures retenues pour cette source (colonne nomTypolog) -- toutes les
# autres (PVF1, Cahiers d'habitats, HIC...) sont ignorées pour l'instant, cf.
# discussion. Comparaison insensible à la casse.
DEMANDE4348_TYPOLOGIES_RETENUES = {"eunis 2012", "corine biotopes"}

# Crosswalk CORINE biotopes -> EUNIS 2012, nécessaire pour les lignes
# nomTypolog="CORINE biotopes" (les lignes EUNIS 2012 n'en ont pas besoin,
# codeHabCit est déjà un code EUNIS natif). Valeur de repli SEULEMENT : la
# priorité va à cat["corine_crosswalk_path"] (ligne type="corine_crosswalk"
# dans le catalogue) puis à inpn_crosswalk_dir (déjà utilisé pour INPN
# polygones, réputé contenir les tables HABREF/CRSP) ; renseigner un chemin
# ici uniquement si aucune des deux entrées catalogue n'existe/ne suffit.
DEMANDE4348_CORINE_CROSSWALK: str | None = None


def load_corine_to_eunis_crosswalk(candidates: list, cd_typo_entre: int = 22,
                                    cd_typo_sortie: int = 7) -> dict:
    """
    Charge le crosswalk officiel CORINE biotopes (cd_typo=22) -> EUNIS 2012
    (cd_typo=7) depuis une table au format CRSP (CD_TYPO_ENTRE/CD_HAB_ENTRE/
    LB_CODE_ENTRE/LB_TYPE_REL/CD_TYPO_SORTIE/LB_CODE_SORTIE...) -- même schéma
    que CRSP_MED_EUNIS_70 (cf. load_med_eunis_crosswalk), vérifié sur
    CRSP_CB_EUNIS_2012_70.csv. Détection par contenu (CD_TYPO_ENTRE/SORTIE),
    pas par nom de colonnes 'corine'/'eunis' qui n'existent pas dans ce
    schéma -- cause du bug précédent (fichiers trouvés mais colonnes jugées
    non reconnaissables).

    Clé de sortie = LB_CODE_ENTRE (code CORINE texte, ex. "43.9"), pas
    CD_HAB_ENTRE (id HabRef interne) : demande_4348 (codeHabCit) et
    zh_selune (CORINE_S) cherchent tous les deux par code CORINE texte.

    Désambiguïsation identique à load_med_eunis_crosswalk : troncature au
    niv3, priorité à LB_TYPE_REL == '=', sinon majorité, sinon premier
    candidat retenu + log des cas réellement ambigus (pas remontés dans le
    dict, qui reste plat par compatibilité avec les appelants existants).

    Retourne {code_corine: eunis_niv3}, vide si rien d'exploitable trouvé.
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
            found = set(p.glob("*orine*")) | set(p.glob("*CB_EUNIS*")) | set(p.glob("*CRSP_CB*"))
            files_to_try.extend(sorted(found))
        elif p.is_file():
            files_to_try.append(p)

    needed_cols = {"CD_TYPO_ENTRE", "LB_CODE_ENTRE", "CD_TYPO_SORTIE", "LB_CODE_SORTIE", "LB_TYPE_REL"}

    for f in files_to_try:
        try:
            if f.suffix.lower() == ".csv":
                df = pd.read_csv(f, sep=";", encoding="utf-8")
            elif f.suffix.lower() in (".xlsx", ".xls"):
                df = pd.read_excel(f)
            else:
                continue
        except UnicodeDecodeError:
            df = pd.read_csv(f, sep=";", encoding="latin1")
        except Exception as e:
            logging.warning("  [corine_eunis] Lecture crosswalk échouée sur %s : %s", f, e)
            continue

        if not needed_cols.issubset(df.columns):
            logging.warning(
                "  [corine_eunis] %s ne contient pas les colonnes attendues %s -- ignoré.",
                f, needed_cols
            )
            continue

        sub = df[
            (df["CD_TYPO_ENTRE"] == cd_typo_entre) & (df["CD_TYPO_SORTIE"] == cd_typo_sortie)
        ].copy()
        if sub.empty:
            logging.warning(
                "  [corine_eunis] %s ne contient aucune ligne CD_TYPO_ENTRE=%s / "
                "CD_TYPO_SORTIE=%s -- ignoré.", f, cd_typo_entre, cd_typo_sortie
            )
            continue

        sub["LB_CODE_ENTRE"] = sub["LB_CODE_ENTRE"].astype("string").str.strip()
        sub["niv3"] = sub["LB_CODE_SORTIE"].map(to_niv3)

        mapping = {}
        n_ambigus = 0
        for code_entre, g in sub.groupby("LB_CODE_ENTRE"):
            niv3_uniques = g["niv3"].unique().tolist()

            if len(niv3_uniques) == 1:
                mapping[code_entre] = niv3_uniques[0]
                continue

            eq = g[g["LB_TYPE_REL"] == "="]
            if eq["niv3"].nunique() == 1:
                mapping[code_entre] = eq["niv3"].iloc[0]
                continue

            counts = g["niv3"].value_counts()
            if len(counts) > 1 and counts.iloc[0] > counts.iloc[1]:
                mapping[code_entre] = counts.index[0]
                continue

            # égalité stricte -- vraie ambiguïté, pas de base pour trancher seul
            mapping[code_entre] = niv3_uniques[0]
            n_ambigus += 1

        logging.info(
            "  [corine_eunis] Crosswalk CORINE->EUNIS chargé depuis %s "
            "(%d codes CORINE résolus, %d ambigus -- retenu = premier candidat, à vérifier).",
            f, len(mapping), n_ambigus
        )
        return mapping

    logging.warning(
        "  [corine_eunis] Aucun fichier de correspondance CORINE biotopes -> EUNIS "
        "trouvé/exploitable parmi %s. Les lignes CORINE biotopes seront ignorées "
        "faute de conversion possible.", [str(c) for c in candidates if c]
    )
    return {}

# -----------------------------------------------------------------------------
# BLOC A -- constantes + fonctions locales
# -----------------------------------------------------------------------------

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



def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Étape 1 — Homogénéisation des sources vers EUNIS niv3 (hors INPe).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--wd", required=True,
                   help="Répertoire de travail (contenant ech_de_ref_catalog_centralise.xlsx)")
    p.add_argument("--out-dir", default=None,
                   help="Dossier de sortie. RECOMMANDÉ : daté, ex. outputs_ech_de_ref_2026-08-19")
    p.add_argument("--all", action="store_true", help="Tout lancer (hors INPe)")
    p.add_argument("--polygones", action="store_true")
    p.add_argument("--points-inpn-ifn", action="store_true")
    p.add_argument("--points-cbn", action="store_true")
    p.add_argument("--rpg", action="store_true")
    p.add_argument("--bdtopo-veg", action="store_true")
    p.add_argument("--zh-selune", action="store_true",
                   help="BDD inventaire ZH SMBS Sélune (référentiel 12/2018, typologie CORINE biotopes).")
    p.add_argument("--tourbieres-ddt-cen", action="store_true",
                   help="Inventaire tourbières DDT73/CEN Savoie 2021 (code_EUNIS déjà natif niv3).")
    p.add_argument("--demande-4348", action="store_true",
                   help="INPN habitats, demande 4348 (EUNIS 2012 + CORINE biotopes uniquement)")
    p.add_argument("--demande-4348-dir", default=None,
                   help="Dossier de repli pour la source demande_4348, si absente du catalogue.")
    p.add_argument("--points-only", action="store_true")
    p.add_argument("--rpg-sample-frac", type=float, default=1.0)
    p.add_argument("--exclude-improbables", action="store_true")
    p.add_argument("--exclude-relictuels", action="store_true")
    p.add_argument("--exclude-artificiels", action="store_true")
    p.add_argument("--exclude-souterrains", action="store_true")
    p.add_argument("--demande_202", action="store_true",
                         help="Traiter la source INPN habitats demande_202 (SOH v2.0).")
    p.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    return p


def main() -> None:
    args = build_parser().parse_args()
    setup_logging(level=args.log_level)

    global DEMANDE4348_FALLBACK_DIR
    if args.demande_4348_dir:
        DEMANDE4348_FALLBACK_DIR = args.demande_4348_dir

    base = Path(args.wd).resolve()
    if not base.exists():
        logging.error("WD introuvable : %s", base)
        raise SystemExit(2)

    if args.all:
        args.polygones = args.points_inpn_ifn = args.points_cbn = args.rpg = args.bdtopo_veg = \
            args.demande_4348 = args.zh_selune = args.tourbieres_ddt_cen = args.demande_202 = True

    catalog_path = base / "ech_de_ref_catalog_centralise.xlsx"
    try:
        cat = load_catalog_xlsx(catalog_path, base)
    except FileNotFoundError as e:
        logging.error(str(e))
        raise SystemExit(4)
    logging.info("Catalogue chargé: %s", catalog_path)

    out_dir = resolve_out_dir(base, args.out_dir or cat.get("out_dir"))
    try:
        log_path = out_dir / "run_step1.log"
        fh = logging.FileHandler(log_path, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%H:%M:%S"))
        logging.getLogger().addHandler(fh)
        logging.info("📁 WD: %s | 📤 OUT: %s", base, out_dir)
    except Exception as e:
        logging.warning("Impossible d'ajouter le fichier log: %s", e)

    if not (args.out_dir or cat.get("out_dir")):
        logging.warning(
            "Aucun --out-dir explicite fourni : le dossier par défaut sera réutilisé/écrasé "
            "au prochain run. Pour garder une trace de CETTE version des données, relancer "
            "avec --out-dir <dossier daté>."
        )

    points_only = bool(args.points_only) or bool(cat["run"]["points_only"])
    rpg_frac = float(args.rpg_sample_frac if args.rpg_sample_frac else 1.0)
    if "rpg_sample_frac" in cat["run"] and cat["run"]["rpg_sample_frac"] not in (None, ""):
        rpg_frac = float(cat["run"]["rpg_sample_frac"])

    f_improb = bool(args.exclude_improbables) or bool(cat["run"]["exclude_improbables"])
    f_relic = bool(args.exclude_relictuels) or bool(cat["run"]["exclude_relictuels"])
    f_art = bool(args.exclude_artificiels) or bool(cat["run"]["exclude_artificiels"])
    f_sout = bool(args.exclude_souterrains) or bool(cat["run"]["exclude_souterrains"])

    # --- Filtres Gayet : entièrement pilotés par l'Excel (niv3_filters_path) ---
    # Cf. discussion : les listes DEFAULT_* en dur ont été retirées. Si le fichier
    # est absent/mal configuré, aucune exclusion relictuels/artificiels/souterrains/
    # improbables n'est appliquée (comportement volontaire, avec warning explicite).
    active_exclude: set[str] = set()
    if cat.get("niv3_filters_path"):
        gf = load_gayet_filters_excel(Path(cat["niv3_filters_path"]))
        if f_improb:
            active_exclude |= gf["improbables"]
        if f_relic:
            active_exclude |= gf["relictuels"]
        if f_art:
            active_exclude |= gf["artificiels"]
        if f_sout:
            active_exclude |= gf["souterrains"]
    else:
        logging.warning(
            "niv3_filters_path non défini dans le catalogue : AUCUN filtre "
            "relictuels/artificiels/souterrains/improbables ne sera appliqué."
        )
    exclude_set = active_exclude

    stability_index = {}
    if cat.get("eunis_stability_path"):
        stability_index = load_eunis_stability_index(cat["eunis_stability_path"])
        logging.info("Stability index chargé: %d codes EUNIS", len(stability_index))
    stable_max_yr = cat["run"].get("stable_max_year")
    unstable_max_yr = cat["run"].get("unstable_max_year")

    # --- promote_niv2_strategy (cf. discussion : jamais câblée dans l'original) ---
    # "copy"  -> les points niv2-seuls (pas de niv3) sont conservés, niv3 := niv2
    # "empty" (ou toute autre valeur) -> comportement inchangé, ces points sont perdus
    # Appliqué UNIQUEMENT à inpn_polygones et inpn_ifn : RPG, BD TOPO et INPe
    # obtiennent leur code EUNIS via un crosswalk interne qui résout toujours
    # jusqu'au niv3 (pas de code niv2 orphelin attendu pour ces sources).
    promote_niv2_strategy = str(cat["run"].get("promote_niv2_strategy", "empty")).strip().lower()
    promote_niv2 = promote_niv2_strategy == "copy"
    logging.info("promote_niv2_strategy = '%s' (promotion active: %s)", promote_niv2_strategy, promote_niv2)

    # --- diag_multicode_export (cf. discussion) ---
    # Diagnostic optionnel : détecte les cellules contenant plusieurs codes EUNIS
    # (ex. "A1.1, A2.3"), silencieusement réduites au premier par _first_code().
    # Désactivable une fois la situation comprise pour un jeu de données donné,
    # pour accélérer les runs de routine -- mais laisse alors ce mécanisme
    # totalement invisible si de nouvelles données introduisent un vrai cas
    # d'ambiguïté (pas juste du bruit comme les cas observés jusqu'ici).
    diag_multicode_enabled = bool(cat["run"].get("diag_multicode_export", True))
    if diag_multicode_enabled:
        logging.info(
            "diag_multicode_export = True : diagnostic multi-code actif pour chaque "
            "source (rapport CSV + export GPKG si des cellules multi-codes sont détectées)."
        )
    else:
        logging.warning(
            "diag_multicode_export = False : diagnostic multi-code DÉSACTIVÉ. Les cellules "
            "contenant plusieurs codes EUNIS (ex. 'A1.1, A2.3') ne seront ni comptées ni "
            "exportées -- _first_code() continuera à n'en garder que le premier, "
            "silencieusement, sans aucune trace dans les logs ni fichiers de sortie."
        )

    acc_points: dict = {}

    # =====================================================================
    # === POLYGONES INPN === (reprend fidèlement les lignes 2070-2169 de
    # l'original ; voir ce fichier pour le détail commenté si besoin de comparer)
    # =====================================================================
    if args.polygones:
        logging.info("=== POLYGONES INPN ===")
        stations_dir = cat.get("inpn_stations_dir")
        csv_list = cat.get("inpn_polygons_csvs", [])
        if not stations_dir or not csv_list:
            logging.error("INPN polygones: 'inpn_stations_dir' ou CSV manquants dans le catalogue.")
        else:
            parts = []
            for csvp in csv_list:
                p = Path(csvp)
                if not p.exists():
                    logging.warning("CSV manquant: %s", p)
                    continue
                try:
                    import pandas as pd
                    df = pd.read_csv(p, sep=";", encoding="utf-8", na_values=["", "NA", "NaN"],
                                      dtype={"id_station": "string"}, low_memory=False)
                    if "id_station" in df.columns:
                        df["id_station"] = df["id_station"].astype("string").str.strip()
                    parts.append(df)
                except Exception as e:
                    logging.warning("Lecture CSV KO %s : %s", p, e)

            import pandas as pd
            import geopandas as gpd
            parts = [df for df in parts if df is not None and not df.empty]
            attribs = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()

            sdir = Path(stations_dir["path"])
            station_files = list(sdir.glob("Stations_polygones_*.shp"))
            if not station_files:
                logging.error("Aucun shapefile 'Stations_polygones_*.shp' dans %s", sdir)
            else:
                polys_parts = []
                for shp in station_files:
                    g = read_vector(shp)
                    g = safe_to_crs(g, 2154)
                    if "id_station" in g.columns:
                        g["id_station"] = g["id_station"].astype("string").str.strip()
                    else:
                        logging.error("Colonne 'id_station' absente dans %s", shp)
                        continue
                    polys_parts.append(g.copy())
                if polys_parts:
                    geom_col = polys_parts[0].geometry.name
                    gpoly = gpd.GeoDataFrame(pd.concat(polys_parts, ignore_index=True), geometry=geom_col, crs="EPSG:2154")

                    flt = cat.get("inpn_stations_dir")
                    if flt:
                        gpoly = _filter_by_year(gpoly, flt.get("min_year"), flt.get("max_year"), flt.get("date_col"))

                    if "id_station" in attribs.columns:
                        dfj = merge_on_key(gpoly, attribs, key="id_station")
                    else:
                        logging.warning("Colonne 'id_station' absente des attributs — jointure ignorée.")
                        dfj = gpoly

                    cross_dir = Path(cat.get("inpn_crosswalk_dir") or "")
                    if cross_dir.exists():
                        try:
                            conv = apply_inpn_typo_crosswalk(dfj.drop(columns=[dfj.geometry.name]), cross_dir)
                            if not conv.empty and "id_station" in conv.columns:
                                dfj = merge_on_key(dfj, conv, key="id_station")
                        except Exception as e:
                            logging.exception("Crosswalk INPN → EUNIS échoué : %s", e)

                    code_col = "code_EUNIS" if "code_EUNIS" in dfj.columns else ("EUNIS_CODE" if "EUNIS_CODE" in dfj.columns else None)
                    if code_col:
                        if diag_multicode_enabled:
                            diag_multi_code_cells(dfj, code_col=code_col, source_name="inpn_polygones", out_dir=out_dir)
                        dfj = clean_to_valid_eunis_niv3_with_promotion(
                            dfj, code_col=code_col, out_col="EUNIS_CODE", dedupe_by_station=True,
                            promote=promote_niv2, source_name="inpn_polygones", out_dir=out_dir,
                        )

                    gdf = polygons_to_points(dfj) if points_only else dfj

                    if stability_index:
                        gdf = _filter_by_year_eunis_aware(
                            gdf, min_year=None, max_year=None,
                            date_col=cat["inpn_stations_dir"].get("date_col"),
                            stability_index=stability_index,
                            stable_max_year=stable_max_yr,
                            unstable_max_year=unstable_max_yr,
                        )

                    gdf = apply_niv3_exclude(gdf, exclude_set)
                    summarize_niv3_with_components(gdf, "inpn_polygones", out_dir, code_col="EUNIS_CODE")
                    acc_points["inpn_polygones"] = gdf

    # =====================================================================
    # === POINTS INPN/IFN ===
    # =====================================================================
    if args.points_inpn_ifn:
        logging.info("=== POINTS INPN/IFN ===")
        if not cat["inpn_ifn_dirs"]:
            logging.error("Aucune source inpn_ifn dans 'datasets'.")
        else:
            pts = lecture_pts_from_catalog(cat["inpn_ifn_dirs"])

            if "EUNIS_CODE" in pts.columns:
                s = pts["EUNIS_CODE"].astype("string").str.upper().str.strip()
                logging.info("INPN/IFN: startswith 'X' = %d", int(s.str.startswith("X", na=False).sum()))
                logging.info("INPN/IFN: codes vides/na = %d", int((s == "").sum()))

            if "EUNIS_2022" not in pts.columns and "EUNIS_c" in pts.columns:
                pts["EUNIS_2022"] = pts["EUNIS_c"]

            # Détection heuristique : la colonne EUNIS_CODE ressemble-t-elle à
            # de l'EUNIS 2012 valide ? Si <20% des valeurs matchent, on suppose
            # que c'est en réalité de l'EUNIS 2022, à convertir.
            if "EUNIS_CODE" in pts.columns and _looks_like_eunis2012(pts["EUNIS_CODE"]) < 0.2:
                pts["EUNIS_2022"] = pts["EUNIS_CODE"]

            # points_crosswalk_dir : dossier contenant les tables de correspondance
            # EUNIS 2022 -> 2012 (compile_corr_EUNIS_2021_2012_v2.csv et
            # CRSP_EUNIS_2022_2012_70.csv). Utilisé UNIQUEMENT si une colonne
            # EUNIS_2022 a été détectée ci-dessus.
            pts_cross_dir = Path(cat.get("points_crosswalk_dir") or "")
            if pts_cross_dir.exists() and "EUNIS_2022" in pts.columns:
                try:
                    cv = convert_eunis_2022_to_2012(pts, pts_cross_dir, col_in="EUNIS_2022")
                    if not cv.empty:
                        pts = pts.join(cv)
                        if "code_EUNIS" in pts.columns:
                            pts["EUNIS_CODE"] = pts["code_EUNIS"]
                        logging.info("INPN/IFN: conversion EUNIS 2022->2012 appliquée.")
                    else:
                        logging.warning("INPN/IFN: conversion 2022->2012 : mapping vide.")
                except Exception as e:
                    logging.warning("INPN/IFN: conversion EUNIS 2022->2012 non appliquée: %s", e)

            if "EUNIS_CODE" not in pts.columns and "code_EUNIS" not in pts.columns:
                for cand in ["EUNIS", "eunis", "EUNIS2012", "eunis2012"]:
                    if cand in pts.columns:
                        pts = pts.rename(columns={cand: "EUNIS_CODE"})
                        break

            code_col = "code_EUNIS" if "code_EUNIS" in pts.columns else ("EUNIS_CODE" if "EUNIS_CODE" in pts.columns else None)
            if code_col:
                if diag_multicode_enabled:
                    diag_multi_code_cells(pts, code_col=code_col, source_name="inpn_ifn", out_dir=out_dir)
                pts = clean_to_valid_eunis_niv3_with_promotion(
                    pts, code_col=code_col, out_col="EUNIS_CODE", dedupe_by_station=False,
                    promote=promote_niv2, source_name="inpn_ifn", out_dir=out_dir,
                )
            else:
                logging.warning("INPN/IFN: pas de colonne EUNIS 2012 après conversion.")

            if stability_index:
                pts = _filter_by_year_eunis_aware(
                    pts, min_year=None, max_year=None, date_col=None,
                    stability_index=stability_index,
                    stable_max_year=stable_max_yr,
                    unstable_max_year=unstable_max_yr,
                )
            pts = apply_niv3_exclude(pts, exclude_set)
            summarize_niv3_with_components(pts, "inpn_ifn", out_dir,
                                            code_col=("code_EUNIS" if "code_EUNIS" in pts.columns else "EUNIS_CODE"))
            acc_points["inpn_ifn"] = pts

    # =====================================================================
    # === POINTS CBN === (pas de filtre temporel : confirmé absent de l'original)
    # =====================================================================
    if args.points_cbn:
        logging.info("=== POINTS CBN ===")
        if not cat["cbn_dirs"]:
            logging.error("Aucune source CBN dans 'datasets'.")
        else:
            pts_cbn = lecture_pts_from_catalog(cat["cbn_dirs"])
            if "code_eunis" in pts_cbn.columns:
                if diag_multicode_enabled:
                    diag_multi_code_cells(pts_cbn, code_col="code_eunis", source_name="cbn", out_dir=out_dir)
                # promote=False : CBN suppose fournir directement du niv3 (à confirmer
                # empiriquement par le diagnostic ci-dessous, pas juste supposé).
                pts_cbn = clean_to_valid_eunis_niv3_with_promotion(
                    pts_cbn, code_col="code_eunis", out_col="EUNIS_CODE",
                    promote=False, source_name="cbn", out_dir=out_dir,
                )
            elif "EUNIS_CODE" in pts_cbn.columns:
                if diag_multicode_enabled:
                    diag_multi_code_cells(pts_cbn, code_col="EUNIS_CODE", source_name="cbn", out_dir=out_dir)
                pts_cbn = clean_to_valid_eunis_niv3_with_promotion(
                    pts_cbn, code_col="EUNIS_CODE", out_col="EUNIS_CODE",
                    promote=False, source_name="cbn", out_dir=out_dir,
                )
            else:
                logging.warning("CBN: aucune colonne code_eunis/EUNIS_CODE.")
            pts_cbn = apply_niv3_exclude(pts_cbn, exclude_set)
            summarize_niv3_with_components(pts_cbn, "cbn", out_dir,
                                            code_col=("code_eunis" if "code_eunis" in pts_cbn.columns else "EUNIS_CODE"))
            acc_points["cbn"] = pts_cbn

    # =====================================================================
    # === RPG ===
    # =====================================================================
    if args.rpg:
        logging.info("=== RPG ===")
        rpg_item = cat["rpg_path"]
        mapping_xlsx = cat["mapping_xlsx"]
        if not rpg_item or not mapping_xlsx:
            logging.error("RPG: chemin RPG ou mapping EUNIS manquant dans le catalogue.")
        else:
            g = read_vector(rpg_item["path"])
            g = safe_to_crs(g, 2154)
            g = _filter_by_year(g, rpg_item.get("min_year"), rpg_item.get("max_year"), rpg_item.get("date_col"))

            use_actif = bool(cat["options"].get("use_actif_filter", True))
            map_df = load_rpg_eunis_mapping_from_excel(Path(mapping_xlsx), use_actif_filter=use_actif)
            g = apply_eunis_mapping_to_rpg(
                g, map_df,
                prefer_continental=cat["options"]["prefer_continental"],
                exclude_vignes_vergers=cat["options"]["exclude_vignes_vergers"],
                drop_non_attribue=cat["options"]["drop_non_attribue"],
                exclude_anecdotique=cat["options"]["exclude_anecdotique"],
            )
            # promote=False : RPG obtient son code EUNIS via le crosswalk RPG_EUNIS_crosswalk.xlsx,
            # qui résout normalement toujours jusqu'au niv3 (à confirmer par le diagnostic).
            if diag_multicode_enabled:
                diag_multi_code_cells(g, code_col="EUNIS_CODE", source_name="rpg", out_dir=out_dir)
            g = clean_to_valid_eunis_niv3_with_promotion(
                g, code_col="EUNIS_CODE", out_col="EUNIS_CODE",
                promote=False, source_name="rpg", out_dir=out_dir,
            )
            min_n = int(cat["run"].get("min_samples_niv3", 50))
            frac_config = float(cat["run"].get("rpg_sample_frac", rpg_frac))
            by = cat["run"].get("rpg_sample_by", "niv3")
            min_keep = int(cat["run"].get("rpg_minority_threshold", 50))
            always_keep = cat["run"].get("rpg_always_keep_classes")

            frac_auto = compute_min_frac_rpg(
                g, min_samples=min_n, niv_col="niv3", safety_factor=1.5,
                min_count_keep_all=min_keep, always_keep=always_keep,
            )
            if frac_auto > frac_config:
                logging.warning(
                    "RPG: fraction catalogue (%.4f) insuffisante -> relevée à %.4f.",
                    frac_config, frac_auto
                )
            frac = max(frac_auto, frac_config)

            if 0 < frac < 1.0:
                if by in g.columns:
                    g = stratified_keep_minority(
                        g, by=by, frac_major=frac, min_count_keep_all=min_keep,
                        always_keep=always_keep, random_state=42,
                    )
                else:
                    g = g.sample(frac=frac, random_state=42)

            for c in ("niv1", "niv2", "niv3", "EUNIS_CODE"):
                if c in g.columns:
                    g[c] = g[c].astype(object)

            g = polygons_only_to_points_if_needed(g, points_only=points_only)
            g = apply_niv3_exclude(g, exclude_set)
            summarize_niv3_with_components(g, "rpg", out_dir, code_col="EUNIS_CODE")
            acc_points["rpg"] = g

    # =====================================================================
    # === BD TOPO Vigne/Verger ===
    # =====================================================================
    if args.bdtopo_veg:
        logging.info("=== BD TOPO Vegetation (Vigne/Verger) ===")
        items = cat["bdtopo_veg_paths"]
        if not items:
            logging.error("Aucun bdtopo_veg dans 'datasets'.")
        else:
            import pandas as pd
            import geopandas as gpd
            parts = []
            for it in items:
                pth = Path(it["path"])
                if not pth.exists():
                    logging.warning("BD TOPO manquant: %s", pth)
                    continue
                g = _read_bdtopo_veg_filtered(pth)
                g = safe_to_crs(g, 2154)
                g = _filter_by_year(g, it.get("min_year"), it.get("max_year"), it.get("date_col"))
                g = _add_eunis_columns(g)
                parts.append(g)
            if parts:
                allg = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), geometry="geometry", crs="EPSG:2154")
                out = polygons_only_to_points_if_needed(allg, points_only=points_only)
                # promote=False : le mapping Vigne/Verger -> FB.4/G1.D est un code niv3
                # complet en dur (_add_eunis_columns), pas de cas niv2-seul attendu.
                if diag_multicode_enabled:
                    diag_multi_code_cells(out, code_col="code_EUNIS", source_name="bdtopo_vv", out_dir=out_dir)
                out = clean_to_valid_eunis_niv3_with_promotion(
                    out, code_col="code_EUNIS", out_col="EUNIS_CODE",
                    promote=False, source_name="bdtopo_vv", out_dir=out_dir,
                )
                out = apply_niv3_exclude(out, exclude_set)

                bd_frac = float(cat["run"].get("bdtopo_vv_frac_major", 0.25))
                bd_min_keep = int(cat["run"].get("bdtopo_vv_min_keep_all", 50))
                out = stratified_keep_minority(out, by="niv3", frac_major=bd_frac, min_count_keep_all=bd_min_keep, random_state=42)

                summarize_niv3_with_components(out, "bdtopo_vv", out_dir, code_col="EUNIS_CODE")
                acc_points["bdtopo_vv"] = out

    # =====================================================================
    # === INPN HABITATS — DEMANDE 4348 (équivalente à INPN-IFN dans son rôle,
    # mais prétraitement différent : multi-nomenclature. Seules EUNIS 2012 et
    # CORINE biotopes sont traitées pour l'instant, cf. discussion ; les
    # autres nomenclatures (PVF1, Cahiers d'habitats, HIC...) sont ignorées.)
    # =====================================================================
    if args.demande_4348:
        logging.info("=== INPN HABITATS — DEMANDE 4348 ===")
        shp_path_str = cat.get("demande4348_path") or _demande4348_fallback_path()
        if not shp_path_str:
            logging.error("Demande 4348 : aucun chemin fourni (ni catalogue, ni --demande-4348-dir).")
            shp_path = None
        else:
            shp_path = Path(shp_path_str)
        if shp_path is None or not shp_path.exists():
            logging.error("Demande 4348 : fichier introuvable : %s", shp_path)
        else:
            import pandas as pd

            pts = read_vector(shp_path)
            pts = safe_to_crs(pts, 2154)
            n_total = len(pts)
            logging.info("Demande 4348 : %d entités lues (%s).", n_total, shp_path.name)

            for col in ("nomTypolog", "codeHabCit"):
                if col not in pts.columns:
                    logging.error("Demande 4348 : colonne obligatoire absente : %s -- source ignorée.", col)
                    n_total = 0

            date_col = "date_integ" if "date_integ" in pts.columns else (
                "date_int_1" if "date_int_1" in pts.columns else None
            )
            if date_col is None:
                logging.warning("Demande 4348 : ni 'date_integ' ni 'date_int_1' trouvée -- pas de filtre stabilité possible.")

            if n_total > 0:
                if DEMANDE4348_GEOM == "poly":
                    pts = polygons_only_to_points_if_needed(pts, points_only=points_only)

                # --- Statistique demandée : répartition des nomenclatures, AVANT tout filtre ---
                typo_counts = pts["nomTypolog"].astype("string").fillna("(vide)").value_counts()
                logging.info(
                    "Demande 4348 : répartition des nomenclatures (nomTypolog) sur %d lignes :\n%s",
                    n_total, typo_counts.to_string()
                )
                typo_csv = out_dir / "diag_demande4348_nomtypolog.csv"
                typo_counts.rename("n_lignes").rename_axis("nomTypolog").reset_index().to_csv(typo_csv, index=False)
                logging.info("Demande 4348 : détail des nomenclatures écrit -> %s", typo_csv)

                typo_norm = pts["nomTypolog"].astype("string").str.strip().str.lower()
                mask_eunis = typo_norm == "eunis 2012"
                mask_corine = typo_norm == "corine biotopes"
                mask_retenu = mask_eunis | mask_corine
                n_eunis = int(mask_eunis.sum())
                n_corine = int(mask_corine.sum())
                n_ignores_nomenclature = n_total - int(mask_retenu.sum())
                logging.info(
                    "Demande 4348 : %d lignes EUNIS 2012 (natif), %d lignes CORINE biotopes "
                    "(à convertir), %d lignes ignorées faute de nomenclature retenue (%.1f%% du total).",
                    n_eunis, n_corine, n_ignores_nomenclature,
                    100 * n_ignores_nomenclature / n_total if n_total else 0.0,
                )

                pts = pts[mask_retenu].copy()
                typo_norm = typo_norm[mask_retenu]

                # EUNIS 2012 : code déjà natif
                pts["EUNIS_CODE"] = pd.NA
                pts.loc[typo_norm == "eunis 2012", "EUNIS_CODE"] = pts.loc[typo_norm == "eunis 2012", "codeHabCit"]

                # CORINE biotopes : conversion via crosswalk (réutilise inpn_crosswalk_dir en priorité)
                corine_mask = (typo_norm == "corine biotopes")
                n_corine_avant = int(corine_mask.sum())
                if n_corine_avant > 0:
                    corine_to_eunis = load_corine_to_eunis_crosswalk([
                        cat.get("corine_crosswalk_path"),
                        cat.get("inpn_crosswalk_dir"),
                        DEMANDE4348_CORINE_CROSSWALK,
                    ])
                    converted = pts.loc[corine_mask, "codeHabCit"].astype("string").str.strip().map(corine_to_eunis)
                    pts.loc[corine_mask, "EUNIS_CODE"] = converted
                    n_corine_convertis = int(converted.notna().sum())
                    logging.info(
                        "Demande 4348 : CORINE biotopes -> EUNIS : %d/%d converties, %d non "
                        "converties (code absent du crosswalk, seront ignorées).",
                        n_corine_convertis, n_corine_avant, n_corine_avant - n_corine_convertis
                    )

                # Lignes sans EUNIS_CODE exploitable (CORINE non converties) -> retirées
                pts = pts[pts["EUNIS_CODE"].notna()].copy()
                n_apres_conversion = len(pts)

                # --- Statistique demandée : contribution finale de cette source ---
                logging.info(
                    "Demande 4348 : BILAN -- %d lignes lues initialement -> %d conservées "
                    "après filtre nomenclature + conversion CORINE (%.1f%% du total initial) "
                    "-> %d ignorées au total (nomenclature non retenue + CORINE non convertible).",
                    n_total, n_apres_conversion,
                    100 * n_apres_conversion / n_total if n_total else 0.0,
                    n_total - n_apres_conversion,
                )

                if date_col:
                    pts = pts.rename(columns={date_col: "date_debut"})

                if diag_multicode_enabled:
                    diag_multi_code_cells(pts, code_col="EUNIS_CODE", source_name="inpn_demande4348", out_dir=out_dir)

                pts = clean_to_valid_eunis_niv3_with_promotion(
                    pts, code_col="EUNIS_CODE", out_col="EUNIS_CODE", dedupe_by_station=False,
                    promote=promote_niv2, source_name="inpn_demande4348", out_dir=out_dir,
                )

                if stability_index and "date_debut" in pts.columns:
                    pts = _filter_by_year_eunis_aware(
                        pts, min_year=None, max_year=None, date_col="date_debut",
                        stability_index=stability_index,
                        stable_max_year=stable_max_yr,
                        unstable_max_year=unstable_max_yr,
                    )
                elif stability_index:
                    logging.warning("Demande 4348 : pas de colonne date -- filtre stabilité EUNIS ignoré.")

                pts = apply_niv3_exclude(pts, exclude_set)
                summarize_niv3_with_components(pts, "inpn_demande4348", out_dir, code_col="EUNIS_CODE")
                acc_points["inpn_demande4348"] = pts

    # =====================================================================
    # === ZH SMBS SÉLUNE (Bdd_inventaire_zh_smbs_referentiel_decembre_2018) ===
    # Typologie CORINE biotopes (champ CORINE_S, ex. "22.3 Communautés
    # amphibies"), confirmée sur le contenu (les couples code/intitulé de
    # CORINE_S correspondent à la nomenclature CORINE biotopes -- le champ
    # ne le dit pas explicitement). Même mécanisme que demande_4348 pour les
    # lignes nomTypolog="CORINE biotopes" : réutilisation du crosswalk
    # officiel CORINE biotopes -> EUNIS 2012 déjà mobilisé ailleurs dans le
    # pipeline (corine_crosswalk_path / inpn_crosswalk_dir), PAS de table
    # ad hoc. CORINE_P (niv2, ex. "22 - EAUX DOUCES STAGNANTES") n'est PAS
    # utilisé : le crosswalk officiel est construit au niveau niv3, un code
    # niv2 n'y matchera pas. TYPO_SAGE (typologie locale au SAGE) est hors
    # périmètre du crosswalk EUNIS/CLC-Ramsar.
    # =====================================================================
    if args.zh_selune:
        logging.info("=== ZH SMBS SÉLUNE ===")
        selune_path = cat.get("zh_selune_path")
        if not selune_path:
            logging.error("ZH Sélune : 'zh_selune_path' absent du catalogue (type='zh_selune').")
        else:
            pts_sel = read_vector(selune_path)
            pts_sel = safe_to_crs(pts_sel, 2154)
            pts_sel = polygons_only_to_points_if_needed(pts_sel, points_only=points_only)
            n_total = len(pts_sel)

            if "CORINE_S" not in pts_sel.columns:
                logging.error("ZH Sélune : colonne 'CORINE_S' absente -- impossible de crosswalker.")
            else:
                # Extraction du code (ex. "22.3 Communautés amphibies" -> "22.3" ;
                # gère aussi les suffixes lettre, ex. "44.A Forêts marécageuses...").
                code_s = pts_sel["CORINE_S"].astype("string").str.strip()
                pts_sel["_corine_code"] = code_s.str.extract(r"^(\d+(?:\.[A-Za-z0-9]+)?)", expand=False)
                n_no_code = int(pts_sel["_corine_code"].isna().sum())
                if n_no_code:
                    logging.warning(
                        "ZH Sélune : %d/%d lignes sans code CORINE_S exploitable (ignorées).",
                        n_no_code, n_total
                    )

                corine_to_eunis = load_corine_to_eunis_crosswalk([
                    cat.get("corine_crosswalk_path"),
                    cat.get("inpn_crosswalk_dir"),
                ])
                if not corine_to_eunis:
                    logging.error("ZH Sélune : crosswalk CORINE->EUNIS introuvable/vide -- source ignorée.")
                else:
                    pts_sel["EUNIS_CODE"] = pts_sel["_corine_code"].map(corine_to_eunis)
                    n_matched = int(pts_sel["EUNIS_CODE"].notna().sum())
                    logging.info(
                        "ZH Sélune : CORINE_S -> EUNIS : %d/%d converties (%d codes CORINE_S "
                        "sans correspondance dans le crosswalk officiel, seront ignorés).",
                        n_matched, n_total, n_total - n_no_code - n_matched
                    )
                    pts_sel = pts_sel[pts_sel["EUNIS_CODE"].notna()].copy()

                    if "DATE_TERRA" in pts_sel.columns:
                        pts_sel = pts_sel.rename(columns={"DATE_TERRA": "date_debut"})

                    if diag_multicode_enabled:
                        diag_multi_code_cells(pts_sel, code_col="EUNIS_CODE",
                                               source_name="zh_selune", out_dir=out_dir)

                    pts_sel = clean_to_valid_eunis_niv3_with_promotion(
                        pts_sel, code_col="EUNIS_CODE", out_col="EUNIS_CODE", dedupe_by_station=False,
                        promote=promote_niv2, source_name="zh_selune", out_dir=out_dir,
                    )

                    if stability_index and "date_debut" in pts_sel.columns:
                        pts_sel = _filter_by_year_eunis_aware(
                            pts_sel, min_year=None, max_year=None, date_col="date_debut",
                            stability_index=stability_index,
                            stable_max_year=stable_max_yr,
                            unstable_max_year=unstable_max_yr,
                        )
                    elif stability_index:
                        logging.warning("ZH Sélune : pas de colonne date -- filtre stabilité EUNIS ignoré.")

                    pts_sel = apply_niv3_exclude(pts_sel, exclude_set)
                    summarize_niv3_with_components(pts_sel, "zh_selune", out_dir, code_col="EUNIS_CODE")
                    acc_points["zh_selune"] = pts_sel

    # =====================================================================
    # === TOURBIÈRES DDT/CEN SAVOIE (Inventaire_tourbieres_2021, Maurienne) =
    # Polygones déjà codés en EUNIS niv3 NATIF (colonne code_EUNIS) -- pas de
    # crosswalk nécessaire, contrairement à zh_selune (CORINE_S) ou
    # demande_4348 (multi-nomenclature). Les deux fichiers fournis
    # (Inventaire_tourbieres_2021.shp et Inventaire_tourbieres_Maurienne_
    # 2021.shp) sont IDENTIQUES (mêmes 242 entités, même emprise, mêmes
    # attributs -- seule la casse de 'opérateur' diffère) : un seul est
    # chargé, cf. catalogue (type='tourbieres_ddt_cen'). Attributs source
    # (surface, id_bdd, site_name, Indice, _Rmean/_Gmean/_Bmean...)
    # volontairement NON conservés (cf. discussion 2026-09-23) -- seul
    # EUNIS_CODE est gardé, + une date fixe '2021' (année du relevé, absente
    # du fichier source) pour que le filtre de stabilité EUNIS puisse
    # s'appliquer comme pour les autres sources datées.
    # =====================================================================
    if args.tourbieres_ddt_cen:
        logging.info("=== TOURBIÈRES DDT/CEN SAVOIE (2021) ===")
        import pandas as pd  # sécurité locale, cf. même pattern plus bas dans le fichier
        tourb_path = cat.get("tourbieres_path")
        if not tourb_path:
            logging.error("Tourbières DDT/CEN : 'tourbieres_path' absent du catalogue (type='tourbieres_ddt_cen').")
        else:
            gdf_tourb = read_vector(tourb_path)
            gdf_tourb = safe_to_crs(gdf_tourb, 2154)
            n_total = len(gdf_tourb)

            if "code_EUNIS" not in gdf_tourb.columns:
                logging.error("Tourbières DDT/CEN : colonne 'code_EUNIS' absente -- source ignorée.")
            else:
                # Entités sans code EUNIS = pas un habitat identifié -> écartées
                codes_clean = gdf_tourb["code_EUNIS"].astype("string").str.strip()
                gdf_tourb = gdf_tourb[codes_clean.notna() & (codes_clean != "")].copy()
                n_sans_code = n_total - len(gdf_tourb)
                logging.info(
                    "Tourbières DDT/CEN : %d/%d entités sans code_EUNIS écartées "
                    "(ne représentent pas un habitat) -- %d conservées.",
                    n_sans_code, n_total, len(gdf_tourb)
                )

                # Ne garder QUE code_EUNIS -> EUNIS_CODE + géométrie ; tous les
                # autres attributs source sont volontairement abandonnés.
                gdf_tourb = gdf_tourb[["code_EUNIS", gdf_tourb.geometry.name]].copy()
                gdf_tourb = gdf_tourb.rename(columns={"code_EUNIS": "EUNIS_CODE"})
                gdf_tourb["date_debut"] = "2021"

                gdf_tourb = polygons_only_to_points_if_needed(gdf_tourb, points_only=points_only)

                if diag_multicode_enabled:
                    diag_multi_code_cells(gdf_tourb, code_col="EUNIS_CODE",
                                           source_name="tourbieres_ddt_cen", out_dir=out_dir)

                gdf_tourb = clean_to_valid_eunis_niv3_with_promotion(
                    gdf_tourb, code_col="EUNIS_CODE", out_col="EUNIS_CODE", dedupe_by_station=False,
                    promote=promote_niv2, source_name="tourbieres_ddt_cen", out_dir=out_dir,
                )

                if stability_index:
                    gdf_tourb = _filter_by_year_eunis_aware(
                        gdf_tourb, min_year=None, max_year=None, date_col="date_debut",
                        stability_index=stability_index,
                        stable_max_year=stable_max_yr,
                        unstable_max_year=unstable_max_yr,
                    )

                gdf_tourb = apply_niv3_exclude(gdf_tourb, exclude_set)
                summarize_niv3_with_components(gdf_tourb, "tourbieres_ddt_cen", out_dir, code_col="EUNIS_CODE")
                acc_points["tourbieres_ddt_cen"] = gdf_tourb



    # =========================================================================
    # === DEMANDE_202 (INPN habitats, standard SOH v2.0) =====================
    # Schéma différent de "POLYGONES INPN" (id_station) -- ici id_evenement /
    # cd_station / id_obs_habitat, cf. discussion. Deux voies de résolution
    # EUNIS distinctes selon la nomenclature d'origine (nom_typo_cite) :
    #   - NatHab-Méditerranée (résolu HabRef, cd_hab) -> crosswalk officiel
    #     CRSP_MED_EUNIS_70 (load_med_eunis_crosswalk).
    #   - Etel / hermelles / zostères Finistère (non résolu HabRef) ->
    #     crosswalk maison sur nom_cite (load_demande202_local_crosswalk).
    # HIC / Cahiers d'habitat de cette source : hors périmètre pour l'instant
    # (cf. note en tête de fichier).
    # =========================================================================
    if args.demande_202:
        logging.info("=== DEMANDE_202 (INPN habitats, SOH v2.0) ===")
        data_paths = cat.get("demande202_data_paths") or []
        shp_path = cat.get("demande202_shp_path")
        med_crosswalk_candidates = [
            cat.get("med_eunis_crosswalk_path"),
            cat.get("inpn_crosswalk_dir"),
        ]
        local_crosswalk_path = cat.get("demande202_local_crosswalk_path")

        def _find_data_path(filename):
            return next((p for p in data_paths if Path(p).name == filename), None)

        obs_path = _find_data_path("obs_habitat.csv")
        evt_path = _find_data_path("evenement.csv")

        if not obs_path or not evt_path or not shp_path:
            logging.error(
                "Demande_202 : fichiers manquants dans le catalogue -- "
                "obs_habitat.csv=%s, evenement.csv=%s, shp=%s -- source ignorée.",
                obs_path, evt_path, shp_path
            )
        else:
            import pandas as pd

            def _read_csv_soh(path):
                try:
                    return pd.read_csv(path, sep=";", encoding="utf-8")
                except UnicodeDecodeError:
                    return pd.read_csv(path, sep=";", encoding="latin1")

            oh = _read_csv_soh(obs_path)
            evt = _read_csv_soh(evt_path)
            gpoly = read_vector(shp_path)
            gpoly = safe_to_crs(gpoly, 2154)
            n_total = len(oh)

            # --- Jointure obs_habitat + evenement + géométrie (shp) ---
            obs = oh[["id_obs_habitat", "id_evenement", "cd_hab",
                      "nom_typo_habref", "nom_typo_cite", "nom_cite"]].copy()
            evt_cols = evt[["id_evenement", "cd_station", "date_obs_debut"]].copy()
            merged = obs.merge(evt_cols, on="id_evenement", how="left")
            gdf = gpoly.merge(merged, on="cd_station", how="left")
            gdf = gdf.rename(columns={"date_obs_debut": "date_debut"})

            # --- Statistique demandée : répartition des nomenclatures, AVANT tout filtre ---
            typo_counts = gdf["nom_typo_cite"].astype("string").fillna("(vide)").value_counts()
            logging.info(
                "Demande_202 : répartition des nomenclatures (nom_typo_cite) sur %d lignes :\n%s",
                len(gdf), typo_counts.to_string()
            )
            typo_csv = out_dir / "diag_demande202_nomtypolog.csv"
            typo_counts.rename("n_lignes").rename_axis("nom_typo_cite").reset_index().to_csv(typo_csv, index=False)
            logging.info("Demande_202 : détail des nomenclatures écrit -> %s", typo_csv)

            gdf["EUNIS_CODE"] = pd.NA

            # --- Voie 1 : NatHab-Méditerranée, résolu HabRef, crosswalk officiel ---
            mask_natmed = (gdf["nom_typo_habref"] == DEMANDE202_NATHABMED_TYPO) & gdf["cd_hab"].notna()
            n_natmed = int(mask_natmed.sum())
            if n_natmed > 0:
                med_mapping = load_med_eunis_crosswalk(med_crosswalk_candidates)
                if med_mapping:
                    cd_hab_vals = gdf.loc[mask_natmed, "cd_hab"]
                    resolved = cd_hab_vals.map(lambda c: med_mapping.get(c, {}).get("eunis_niv3"))
                    is_ambig = cd_hab_vals.map(lambda c: med_mapping.get(c, {}).get("is_ambiguous", False))
                    gdf.loc[mask_natmed, "EUNIS_CODE"] = resolved
                    gdf.loc[mask_natmed, "eunis_ambigu"] = is_ambig
                    n_natmed_ok = int(resolved.notna().sum())
                    n_natmed_ambig = int(is_ambig.fillna(False).sum())
                    logging.info(
                        "Demande_202 : NatHab-Méditerranée -> EUNIS (CRSP_MED_EUNIS_70) : "
                        "%d/%d converties, dont %d marquées ambiguës (eunis_ambigu=True, "
                        "à vérifier avant modélisation), %d non converties (cd_hab absent "
                        "du crosswalk officiel -- cf. 1002/1102 à confirmer).",
                        n_natmed_ok, n_natmed, n_natmed_ambig, n_natmed - n_natmed_ok
                    )
                else:
                    logging.error("Demande_202 : crosswalk NatHab-Med->EUNIS introuvable/vide "
                                  "-- %d lignes NatHab-Méditerranée ignorées.", n_natmed)

            # --- Voie 2 : Etel / hermelles / zostères Finistère, crosswalk maison ---
            mask_local = gdf["nom_typo_cite"].isin(DEMANDE202_TYPOLOGIES_LOCALES)
            n_local = int(mask_local.sum())
            if n_local > 0:
                local_mapping = load_demande202_local_crosswalk(local_crosswalk_path)
                if local_mapping:
                    keys = list(zip(gdf.loc[mask_local, "nom_typo_cite"], gdf.loc[mask_local, "nom_cite"]))
                    resolved_local = pd.Series(
                        [local_mapping.get(k) for k in keys], index=gdf.loc[mask_local].index
                    )
                    gdf.loc[mask_local, "EUNIS_CODE"] = resolved_local
                    n_local_ok = int(resolved_local.notna().sum())
                    logging.info(
                        "Demande_202 : Etel/hermelles/zostères -> EUNIS (crosswalk maison) : "
                        "%d/%d converties (non converties = anthropique/mosaïques/absence "
                        "d'herbier, exclues par construction du crosswalk).",
                        n_local_ok, n_local
                    )
                else:
                    logging.error("Demande_202 : crosswalk local introuvable/vide -- "
                                  "%d lignes Etel/hermelles/zostères ignorées.", n_local)

            n_hors_perimetre = len(gdf) - n_natmed - n_local
            if n_hors_perimetre > 0:
                logging.warning(
                    "Demande_202 : %d lignes hors périmètre de ce bloc (HIC, Cahiers "
                    "d'habitat...) -- ignorées pour l'instant, cf. note en tête de fichier.",
                    n_hors_perimetre
                )

            gdf = gdf[gdf["EUNIS_CODE"].notna()].copy()
            n_apres_conversion = len(gdf)
            logging.info(
                "Demande_202 : BILAN -- %d lignes lues initialement -> %d conservées "
                "après conversion EUNIS (%.1f%% du total initial).",
                n_total, n_apres_conversion,
                100 * n_apres_conversion / n_total if n_total else 0.0,
            )

            if n_apres_conversion > 0:
                gdf = polygons_only_to_points_if_needed(gdf, points_only=points_only)

                if diag_multicode_enabled:
                    diag_multi_code_cells(gdf, code_col="EUNIS_CODE", source_name="demande_202", out_dir=out_dir)

                gdf = clean_to_valid_eunis_niv3_with_promotion(
                    gdf, code_col="EUNIS_CODE", out_col="EUNIS_CODE", dedupe_by_station=False,
                    # promote=True codé en dur (pas promote_niv2, le réglage global) :
                    # seuls les cd_hab NatHab-Med réellement ambigus (994/1004/1010,
                    # gradient d'exposition non capturé par la source) arrivent ici
                    # en niv2 seul (via load_med_eunis_crosswalk) -- ils sont
                    # réintégrés en niv3:=niv2 plutôt que silencieusement perdus.
                    # N'affecte pas promote_niv2_strategy des autres sources.
                    promote=True, source_name="demande_202", out_dir=out_dir,
                )

                if stability_index and "date_debut" in gdf.columns:
                    gdf = _filter_by_year_eunis_aware(
                        gdf, min_year=None, max_year=None, date_col="date_debut",
                        stability_index=stability_index,
                        stable_max_year=stable_max_yr,
                        unstable_max_year=unstable_max_yr,
                    )
                elif stability_index:
                    logging.warning("Demande_202 : pas de colonne date -- filtre stabilité EUNIS ignoré.")

                gdf = apply_niv3_exclude(gdf, exclude_set)
                summarize_niv3_with_components(gdf, "demande_202", out_dir, code_col="EUNIS_CODE")
                acc_points["demande_202"] = gdf


    # =====================================================================
    # === FUSION + SAUVEGARDE INTERMÉDIAIRE (NOUVEAU — cœur de l'étape 1) ===
    # =====================================================================
    if not acc_points:
        logging.error("Aucune source traitée — rien à unifier. Vérifier les flags --polygones/--rpg/etc.")
        raise SystemExit(1)

    unified = unify_points_sources(acc_points)

    # --- Conflits multilabels : export GPKG + retrait du pipeline (drop) ---
    # En attendant une vérification à dire d'expert (protocole non encore défini,
    # cf. discussion), ces points ne sont PAS intégrés avec un label choisi
    # arbitrairement — ils sont exportés pour inspection QGIS puis retirés.
    import pandas as pd  # déjà importé plus haut dans le fichier, sécurité locale

    if "geom_id" not in unified.columns:
        unified["geom_id"] = _make_geom_id(unified)

    conflict_counts = (
        unified.assign(_lab=unified["niv3"].astype("string").replace("", pd.NA))
        .dropna(subset=["_lab"])
        .groupby(["geom_id", "source"])["_lab"]
        .nunique()
    )
    conflict_keys = conflict_counts[conflict_counts > 1].index

    conflict_mask = unified.set_index(["geom_id", "source"]).index.isin(conflict_keys)
    n_geoms_conflict = len(conflict_keys)

    if n_geoms_conflict > 0:
        conflicts_gdf = unified[conflict_mask].copy()
        # geom_id est en uint64 (jusqu'à ~1.8e19), mais GPKG/GDAL n'accepte que
        # des entiers signés 64 bits (~9.2e18 max) -> OverflowError à l'export.
        # On le convertit en texte, uniquement pour l'export (aucun impact sur
        # le reste du pipeline, qui continue à utiliser la version uint64).
        conflicts_gdf["geom_id"] = conflicts_gdf["geom_id"].astype(str)
        conflicts_gpkg = out_dir / "points_multilabel_conflicts_before_filters.gpkg"
        conflicts_gdf.to_file(conflicts_gpkg, driver="GPKG")
        logging.warning(
            "Conflits multilabels : %d points/polygones (%d lignes) exportés en GPKG "
            "avant retrait : %s. Ils sont RETIRÉS de la suite du pipeline "
            "(strategy='drop') en attendant une vérification/intégration à dire d'expert.",
            n_geoms_conflict, len(conflicts_gdf), conflicts_gpkg
        )
    else:
        logging.info("Aucun conflit multilabel détecté — pas d'export GPKG nécessaire.")

    unified = resolve_multi_label(
        unified, label_col="niv3", source_col="source", strategy="drop",
        report_csv=(out_dir / "report_multilabel_conflicts_before_filters.csv").as_posix()
    )

    # Rapport EUNIS avant tout filtre — c'est CE fichier qui alimentera l'étape 3
    summarize_niv3_with_components(
        unified, "unified_BEFORE_MIN_SAMPLES", out_dir,
        code_col=("code_EUNIS" if "code_EUNIS" in unified.columns else "EUNIS_CODE")
    )

    keep = [c for c in KEEP_COLS if c in unified.columns] + [unified.geometry.name]
    unified_export = unified[keep].copy()

    out_parquet = out_dir / "unified_niv3_pre_crosswalk.parquet"
    out_gpkg = out_dir / "unified_niv3_pre_crosswalk.gpkg"
    unified_export.to_parquet(out_parquet)
    unified_export.to_file(out_gpkg, driver="GPKG")

    logging.info("=== FIN ÉTAPE 1 ===")
    logging.info("Jeu unifié niv3 (pré-crosswalk) : %d points -> %s", len(unified_export), out_parquet)
    logging.info("Sources incluses: %s", sorted(acc_points.keys()))
    logging.info("Rappel : l'INPe n'est PAS dans ce fichier — il est ajouté à l'étape 2.")


if __name__ == "__main__":
    main()
