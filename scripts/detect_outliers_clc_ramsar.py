# -*- coding: utf-8 -*-
"""
detect_outliers_clc_ramsar.py
==============================
VERSION 9 — Corrige deux bugs de détection des features découverts le
2026-10-07 lors du diagnostic du run dataset_quality sur un run patché
(cf. discussion) :

  [1] FUITE DU LABEL CIBLE DANS LES FEATURES (détection automatique)
      _KNOWN_NON_FEATURE_COLS excluait "clc_ramsar_group1" et
      "clc_ramsar_group1_corrected", mais pas "clc_ramsar_group" (sans le
      "1") -- qui est pourtant le nom réel de la colonne produite par
      build_clc_ramsar_group.py, et qui est de surcroît numérique
      (int64). En détection automatique, cette colonne pouvait donc être
      traitée comme variable prédictive alors qu'elle est le label cible
      lui-même. Corrigé par deux moyens complémentaires : (a) ajout de
      "clc_ramsar_group" / "clc_ramsar_group_corrected" à
      _KNOWN_NON_FEATURE_COLS (défense statique, alignée sur le correctif
      ARTIFACT_COLS de dataset_quality le même jour) ; (b) exclusion
      dynamique de cfg["class_col"] dans detect_feature_cols, pour ne plus
      dépendre du fait que son nom exact soit présent dans la liste statique
      -- même principe que ignore_cols |= {args.target} côté
      dataset_quality.

  [2] MODE PLAGE (first_feature_col/last_feature_col) AVEUGLE AU
      RÉORDONNANCEMENT DES COLONNES
      cols[index(first):index(last)+1] prend tout ce qui se trouve entre
      les deux positions dans l'ordre des colonnes du FICHIER, sans aucune
      vérification. Sur le fichier produit par sampling_from_patched pour
      ce run, geometry.x/geometry.y sont intercalées entre deux groupes de
      variables, avec Id/Io/Ioe/Ios1-4/Isbm/RGE placées après -- aucune
      plage ne peut capturer l'ensemble sans inclure aussi les
      coordonnées. RGE et la majorité des indices bioclimatiques se
      retrouvaient ainsi silencieusement exclus. Corrigé : le mode plage
      est maintenant validé contre la détection automatique (même filtre
      numérique + _KNOWN_NON_FEATURE_COLS) ; tout écart (variable
      candidate hors plage, ou colonne non-feature glissée dans la plage)
      fait désormais échouer le run avec le détail des colonnes en cause,
      plutôt que de disparaître sans trace.

Cette version ne change aucun paramètre ni aucune sortie par ailleurs --
seule la fonction detect_feature_cols et son appel dans main() sont
modifiés. Le reste de ce changelog (v8) est conservé ci-dessous pour
mémoire.

---

VERSION 8 — Extension directe de la version précédente.

NOUVEAUTÉS v8 (2026-09-22, cf. discussion "log manquant + comment juger si
le résultat est satisfaisant") :

  [1] LOG PERSISTANT (console + fichier horodaté)
      Absent en v5 -- aucun logging.FileHandler nulle part, seulement des
      print(). Même convention que patch_post_correction / sampling_from_
      patched : detect_outliers_<timestamp>.log à côté de output_csv.

  [2] SUIVI DE LA PERTE DUE AU BALANCING (angle mort de v5)
      Le rapport par classe de v5 (filter_report_detect_outliers_v5.csv) ne
      comparait avant/après IF que sur un effectif DÉJÀ plafonné par le
      balancing cap (5000/classe par défaut) -- une classe à 50 000 points
      plafonnée à 5 000 puis réduite de 12% par l'IF affichait "avant=5000,
      après=4400", sans qu'aucune trace des 45 000 points perdus au
      balancing n'apparaisse nulle part. Nouvelles colonnes :
      effectif_brut_avant_tout, effectif_avant_balancing,
      effectif_apres_balancing, n_perdu_balancing, pct_perdu_total.

  [3] RAPPORT DE TAUX DE SUPPRESSION PAR TUILE (_source_file)
      Nouveau : diag_suppression_par_tuile_<ts>.csv -- pour chaque tuile,
      % de points supprimés (minoritaire + balancing + IF confondus). Une
      tuile avec un taux très supérieur à la moyenne nationale peut indiquer
      un problème propre à cette tuile (classes rares concentrées, données
      bruitées) plutôt que des outliers "normaux" -- signal à croiser avec
      les diagnostics de patch_post_correction.

  [4] DISTRIBUTION FINALE (après nettoyage complet)
      Nouveau graphique distrib_apres_nettoyage.png, à côté de l'existant
      "avant filtre" -- comparaison visuelle directe de la forme de la
      distribution avant/après.

  [5] RÉSUMÉ GLOBAL EN JSON
      detect_outliers_summary_<ts>.json : chiffres clés (points/classes
      avant-après, % conservé, seuils utilisés, tuiles à taux de suppression
      élevé) -- pour juger rapidement, sans rouvrir tous les CSV, si le
      résultat d'un run est dans les clous ou mérite d'être creusé.

Compatibilité : tous les paramètres et sorties de v5 sont conservés
inchangés (même config, mêmes fichiers GPKG/CSV/parquet en sortie, même
format de rapport filter_report) -- uniquement des AJOUTS.

Compatibilité interfaces :
  Entrée  : sampled_merged_for_detect_outliers.gpkg (ou .parquet)
            produit par sampling_from_patched.py
  Sortie  : GPKG + CSV + parquet → input de dataset_quality et training_rf

USAGE :
    python detect_outliers_clc_ramsar.py --config detect_outliers_config.json

Exemple d'appel Spyder (runfile) — adapter le chemin de travail local :
    runfile('<chemin_local>/scripts/detect_outliers_clc_ramsar.py',
            args='--config <chemin_local>/scripts/detect_outliers_config.json')

@author: cartoMH 2026
"""

import argparse
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

import geopandas as gpd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import seaborn as sns
from sklearn.ensemble import IsolationForest
from sklearn.preprocessing import StandardScaler

try:
    from pyogrio import read_dataframe as _pyogrio_read
    _USE_PYOGRIO = True
except ImportError:
    _USE_PYOGRIO = False

# Logger module-level : les handlers (console + fichier) sont attachés dans
# main() une fois les chemins de sortie connus (dépendent de la config).
# Toutes les fonctions du module utilisent cet unique logger.
log = logging.getLogger("detect_outliers")
log.setLevel(logging.INFO)


# ─────────────────────────────────────────────────────────────────────────────
# CONFIG PAR DÉFAUT
# ─────────────────────────────────────────────────────────────────────────────
DEFAULT_CONFIG = {
    "input_file":     "",
    "output_gpkg":    "",
    "output_csv":     "",
    "output_parquet": "",   # Laisser "" pour désactiver
    "figures_dir":    "",

    "class_col": "clc_ramsar_group",

    # Classes retirées avant tout traitement (filtre minoritaire, balancing,
    # IF) pour une raison structurelle (concentration géo, mixed-pixel...),
    # pas pour leur taux de bruit. Laisser [] pour ne rien exclure ici.
    "exclude_classes": [],

    # Colonnes label + traçabilité à conserver (hors features)
    "classes_col": [
        "niv3", "clc_ramsar_primary", "clc_ramsar_primary_corrected",
        "source", "_source_file",
        "correction_appliquee", "correction_priorite", "her1_code",
    ],
    "coord_cols": ["geometry.x", "geometry.y"],

    # Détection features : renseigner les deux pour une plage explicite,
    # laisser vide pour la détection automatique par exclusion.
    "first_feature_col": "",
    "last_feature_col":  "",

    "balancing_cap_per_class":    {},

    "contamination_rate": 0.10,
    "contamination_per_class": {
    },

    "source_tier" : {},

    "minority_filter_mode":             "quantile",
    "minority_filter_threshold_manual": 30,
    "minority_filter_quantile":         0.25,

    "if_min_pts_mode":     "quantile",
    "if_min_pts_quantile": 0.25,
    "if_min_pts_manual":   30,

    "balancing_cap":          5000,
    "balancing_random_state": 42,

    # Seuil au-delà duquel une tuile est signalée dans le rapport [3] comme
    # ayant un taux de suppression anormalement élevé (multiple du taux
    # national moyen). 2.0 = signalée si son taux dépasse 2x la moyenne.
    "tile_removal_alert_ratio": 2.0,

    "save_figures":  True,
    "top_n_classes": 15,
}

# Colonnes jamais considérées comme features
_KNOWN_NON_FEATURE_COLS = {
    "niv3", "niv2", "niv1", "source", "EUNIS_CODE",
    "clc_ramsar_primary", "clc_ramsar_primary_corrected",
    "clc_ramsar_group", "clc_ramsar_group_corrected",       # v9 : label cible de la
    "clc_ramsar_group1", "clc_ramsar_group1_corrected",     #      nomenclature regroupée (int64,
                                                             #      donc numérique -- fuite possible
                                                             #      sans cette exclusion, cf. changelog v9)
    "correction_appliquee", "correction_priorite", "her1_code",
    "_source_file", "geometry", "geometry.x", "geometry.y",
    "x2154", "y2154", "geometry_wkt",
    "tile_id_assigned", "geom_id", "id", "fid", "objectid",
}


# ─────────────────────────────────────────────────────────────────────────────
# CHARGEMENT CONFIG
# ─────────────────────────────────────────────────────────────────────────────

def load_config(config_path: str | None) -> dict:
    cfg = DEFAULT_CONFIG.copy()
    cfg["contamination_per_class"] = dict(DEFAULT_CONFIG["contamination_per_class"])
    cfg["balancing_cap_per_class"] = dict(DEFAULT_CONFIG["balancing_cap_per_class"])
    cfg["source_tier"] = dict(DEFAULT_CONFIG["source_tier"])
    if config_path and Path(config_path).exists():
        with open(config_path, "r", encoding="utf-8") as f:
            user_cfg = json.load(f)
        if "contamination_per_class" in user_cfg:
            cfg["contamination_per_class"].update(user_cfg.pop("contamination_per_class"))
        if "balancing_cap_per_class" in user_cfg:
            cfg["balancing_cap_per_class"].update(user_cfg.pop("balancing_cap_per_class"))
        if "source_tier" in user_cfg:
            cfg["source_tier"].update(user_cfg.pop("source_tier"))
        cfg.update(user_cfg)
        print(f"[CONFIG] chargé depuis : {config_path}")
    else:
        print("[CONFIG] aucun fichier config — valeurs par défaut.")

    return cfg


def get_contamination_for_class(cls, cfg: dict) -> float:
    per_class = cfg.get("contamination_per_class", {})
    # Normaliser la clé : supprimer le .0 éventuel (si la colonne est float64)
    key = str(cls).strip()
    if key.endswith(".0"):
        key = key[:-2]
    return float(per_class.get(key, cfg.get("contamination_rate", 0.10)))

_UNKNOWN_SOURCES_SEEN = set()

def get_tier_for_source(src, cfg, default=2):
    tier_map = cfg.get("source_tier", {})
    key = str(src).strip()
    if key not in tier_map and key not in _UNKNOWN_SOURCES_SEEN:
        log.warning("  Source inconnue dans source_tier : '%s' → tier %d par défaut", key, default)
        _UNKNOWN_SOURCES_SEEN.add(key)
    return tier_map.get(key, default)


# ─────────────────────────────────────────────────────────────────────────────
# LECTURE
# ─────────────────────────────────────────────────────────────────────────────

def _read_input(path: str) -> gpd.GeoDataFrame:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Fichier d'entrée introuvable : {p}")
    if p.suffix == ".parquet":
        df = pd.read_parquet(str(p))
        x_col = "geometry.x" if "geometry.x" in df.columns else "x2154"
        y_col = "geometry.y" if "geometry.y" in df.columns else "y2154"
        if x_col not in df.columns:
            raise ValueError(f"Parquet sans colonnes de coordonnées ({x_col}/{y_col}).")
        geom = gpd.points_from_xy(df[x_col], df[y_col])
        return gpd.GeoDataFrame(df, geometry=geom, crs="EPSG:2154")
    if _USE_PYOGRIO:
        return _pyogrio_read(str(p))
    return gpd.read_file(str(p))


# ─────────────────────────────────────────────────────────────────────────────
# DÉTECTION AUTOMATIQUE DES FEATURES
# ─────────────────────────────────────────────────────────────────────────────

def detect_feature_cols(gdf: gpd.GeoDataFrame,
                        first_col: str = "", last_col: str = "",
                        class_col: str = "") -> list[str]:
    cols = list(gdf.columns)

    # v9 : exclusion dynamique de la colonne label en plus de la liste
    # statique -- ne dépend plus de ce que _KNOWN_NON_FEATURE_COLS prévoit
    # explicitement pour cette nomenclature (cf. changelog v9, [1]).
    non_feature = set(_KNOWN_NON_FEATURE_COLS)
    if class_col:
        non_feature.add(class_col)

    # Référence : ce que la détection automatique considérerait comme
    # features, quel que soit le mode utilisé ensuite -- sert à valider
    # le mode plage, qui est aveugle à l'ordre réel des colonnes du fichier.
    numeric_cols = gdf.select_dtypes(include=[np.number]).columns.tolist()
    auto_features = [c for c in numeric_cols if c not in non_feature]

    if first_col and last_col:
        if first_col not in cols:
            raise ValueError(f"first_feature_col '{first_col}' absent.")
        if last_col not in cols:
            raise ValueError(f"last_feature_col '{last_col}' absent.")
        features = cols[cols.index(first_col): cols.index(last_col) + 1]

        # Filtre de sécurité : une colonne non-numérique ou connue comme
        # non-feature (label inclus) ne doit pas se glisser dans la plage.
        features = [c for c in features
                    if c in numeric_cols and c not in non_feature]

        # Garde-fou v9 : la plage est fragile à tout réordonnancement de
        # colonnes (patch, fusion...) -- cf. incident 2026-10-07 où RGE et
        # la majorité des indices bioclimatiques sont sortis silencieusement
        # de la plage configurée. On compare donc à la détection
        # automatique et on signale tout écart au lieu de le laisser passer.
        missing = sorted(set(auto_features) - set(features))
        if missing:
            raise RuntimeError(
                f"{len(missing)} variable(s) numérique(s) candidate(s) sont "
                f"hors de la plage '{first_col}'→'{last_col}' et seraient "
                f"exclues silencieusement : {missing}. Vérifier l'ordre des "
                f"colonnes du fichier d'entrée, ou laisser first_feature_col/"
                f"last_feature_col vides pour utiliser la détection "
                f"automatique."
            )
        log.info("  Features par plage '%s'→'%s' : %d colonnes (validées contre la détection automatique)",
                 first_col, last_col, len(features))
    else:
        features = auto_features
        log.info("  Features par exclusion automatique : %d colonnes", len(features))
        if not features:
            raise RuntimeError(
                "Aucune feature détectée. Renseigner first_feature_col / last_feature_col."
            )
    log.info("  Première : %s  |  Dernière : %s", features[0], features[-1])

    return features


# ─────────────────────────────────────────────────────────────────────────────
# UTILITAIRES
# ─────────────────────────────────────────────────────────────────────────────

def save_or_show(fig, path, name):
    if path:
        out = Path(path) / name
        out.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(str(out), dpi=150, bbox_inches="tight")
        log.info("  [FIG] %s", out)
    plt.close(fig)


def detect_outliers_isolation_forest(df, features, contamination=0.10):
    work = df.copy()
    X = work[features].apply(pd.to_numeric, errors="coerce").replace([np.inf, -np.inf], np.nan)
    X = X.fillna(X.median(numeric_only=True))
    X_scaled = StandardScaler().fit_transform(X.values)
    mask = IsolationForest(contamination=contamination, random_state=42, n_jobs=-1).fit_predict(X_scaled) != -1
    return work.loc[mask].copy()


def compute_minority_threshold(counts, mode, manual_threshold, quantile):
    if mode == "quantile":
        return int(np.percentile(counts.values, quantile * 100)), f"quantile_{quantile}"
    return int(manual_threshold), "manual"


def plot_class_distribution(vc, title, figures_dir, fname, top_n=15):
    top = vc.nlargest(top_n).sort_values()
    fig, ax = plt.subplots(figsize=(10, max(4, len(top) * 0.4)))
    ax.barh(top.index.astype(str), top.values)
    ax.set_xlabel("Nombre d'observations")
    ax.set_title(title)
    plt.tight_layout()
    save_or_show(fig, figures_dir, fname)


def plot_minority_pie(report_df, figures_dir):
    dropped = report_df[report_df["statut_filtre"] == "DROPPED"]
    if dropped.empty:
        return
    fig, ax = plt.subplots(figsize=(8, 8))
    top = dropped.nlargest(30, "effectif_avant_if")
    ax.pie(top["effectif_avant_if"].values, labels=top["classe"].astype(str),
           autopct="%1.1f%%", startangle=140,
           colors=sns.color_palette("tab20", len(top)))
    ax.set_title("Classes filtrées (DROPPED)")
    plt.tight_layout()
    save_or_show(fig, figures_dir, "minority_classes_pie.png")


def plot_contamination_rates(contamination_map, figures_dir):
    if not contamination_map or not figures_dir:
        return
    df_c = pd.DataFrame(sorted(contamination_map.items(), key=lambda x: x[1]),
                        columns=["classe", "contamination"])
    colors = ["#d62728" if r >= 0.15 else "#ff7f0e" if r >= 0.10 else "#2ca02c"
              for r in df_c["contamination"]]
    fig, ax = plt.subplots(figsize=(10, max(4, len(df_c) * 0.3)))
    ax.barh(df_c["classe"].astype(str), df_c["contamination"], color=colors)
    ax.axvline(0.10, color="black", linestyle="--", lw=0.8, label="Taux global")
    ax.set_xlabel("Taux de contamination IF")
    ax.set_title("Contamination Isolation Forest par classe")
    ax.legend(fontsize=8)
    plt.tight_layout()
    save_or_show(fig, figures_dir, "contamination_rates_per_class.png")


def sample_stratified_by_tier(grp, keep, cfg, rs):
    if keep >= len(grp):
        return grp
    if "source" not in grp.columns:
        log.warning("  Colonne 'source' absente — fallback échantillonnage aléatoire.")
        return grp.sample(keep, random_state=rs)
    tiers = grp["source"].map(lambda s: get_tier_for_source(s, cfg))
    parts, remaining = [], keep
    for t in sorted(tiers.unique()):
        sub = grp[tiers == t]
        n_take = min(len(sub), remaining)
        if n_take > 0:
            parts.append(sub.sample(n_take, random_state=rs))
        remaining -= n_take
        if remaining <= 0:
            break
    return pd.concat(parts, ignore_index=True)

# ─────────────────────────────────────────────────────────────────────────────
# RAPPORT DE SUPPRESSION PAR TUILE
# ─────────────────────────────────────────────────────────────────────────────

def build_tile_removal_report(gdf_avant: pd.DataFrame, gdf_apres: pd.DataFrame,
                              alert_ratio: float) -> pd.DataFrame:
    """
    Compare, pour chaque _source_file, l'effectif AVANT tout filtre (après
    dropna features, mais avant filtre minoritaire/balancing/IF) à l'effectif
    FINAL conservé dans gdf_apres (le gdf_cleaned exporté).

    Ne distingue pas la cause de la suppression (minoritaire vs balancing vs
    IF) -- c'est un signal d'ensemble : une tuile avec un taux très supérieur
    à la moyenne nationale mérite d'être regardée en détail (via le rapport
    par classe, ou les diagnostics de patch_post_correction pour cette
    tuile), pas forcément un problème en soi.
    """
    if "_source_file" not in gdf_avant.columns:
        log.warning("  [TUILES] Colonne '_source_file' absente -- rapport par tuile ignoré.")
        return pd.DataFrame()

    n_avant = gdf_avant["_source_file"].value_counts()
    n_apres = gdf_apres["_source_file"].value_counts() if "_source_file" in gdf_apres.columns else pd.Series(dtype=int)

    rows = []
    for tuile, n_a in n_avant.items():
        n_p = int(n_apres.get(tuile, 0))
        pct_supprime = round(100 * (n_a - n_p) / n_a, 1) if n_a else 0.0
        rows.append({
            "_source_file": tuile, "n_avant": int(n_a), "n_apres": n_p,
            "n_supprime": int(n_a - n_p), "pct_supprime": pct_supprime,
        })
    df = pd.DataFrame(rows).sort_values("pct_supprime", ascending=False)

    taux_moyen = round(100 * (df["n_avant"].sum() - df["n_apres"].sum()) / df["n_avant"].sum(), 1)
    seuil_alerte = taux_moyen * alert_ratio
    df["alerte_taux_eleve"] = df["pct_supprime"] > seuil_alerte

    n_alertes = int(df["alerte_taux_eleve"].sum())
    log.info("  [TUILES] Taux de suppression moyen national : %.1f%% (%d tuile(s))",
              taux_moyen, len(df))
    if n_alertes > 0:
        alertes = df[df["alerte_taux_eleve"]].head(15)
        log.warning(
            "  [TUILES] %d tuile(s) avec un taux de suppression > %.0fx la moyenne "
            "(%.1f%%) -- à examiner en priorité :\n%s",
            n_alertes, alert_ratio, seuil_alerte,
            alertes[["_source_file", "n_avant", "n_apres", "pct_supprime"]].to_string(index=False)
        )
    else:
        log.info("  [TUILES] Aucune tuile avec un taux de suppression anormalement élevé.")

    return df


# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────

def main(cfg: dict):
    for req in ("input_file", "output_gpkg", "output_csv"):
        if not cfg.get(req):
            print(f"[ERREUR] '{req}' manquant dans la config.")
            sys.exit(1)

    # ── Log : console + fichier horodaté, à côté de output_csv ──────────────
    out_dir_path = Path(cfg["output_csv"]).parent
    out_dir_path.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = out_dir_path / f"detect_outliers_{timestamp}.log"

    log.handlers.clear()  # évite les doublons si main() est rappelé dans la même session Spyder
    fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s")
    sh = logging.StreamHandler(sys.stdout); sh.setFormatter(fmt)
    fh = logging.FileHandler(str(log_path), encoding="utf-8"); fh.setFormatter(fmt)
    log.addHandler(sh); log.addHandler(fh)
    log.info("Log de ce run également sauvegardé dans : %s", log_path)
    log.info("=" * 60)
    log.info("  detect_outliers_clc_ramsar.py")
    log.info("  Pipeline : sampling → DETECT_OUTLIERS → dataset_quality")
    log.info("=" * 60)

    figures_dir         = cfg.get("figures_dir") or None
    class_col           = cfg["class_col"]
    classes_col         = cfg["classes_col"]
    coord_cols          = cfg["coord_cols"]
    contamination_global= float(cfg["contamination_rate"])
    contamination_pc    = cfg.get("contamination_per_class", {})
    top_n               = int(cfg.get("top_n_classes", 15))
    tile_alert_ratio    = float(cfg.get("tile_removal_alert_ratio", 2.0))


    if figures_dir:
        Path(figures_dir).mkdir(parents=True, exist_ok=True)

    log.info("[CONFIG] Taux global : %s", contamination_global)
    if contamination_pc:
        log.info("  %d classes avec taux spécifique", len(contamination_pc))

    # ── 1. Chargement ────────────────────────────────────────────────────────
    log.info("[1] Chargement : %s", cfg["input_file"])
    gdf = _read_input(cfg["input_file"])
    crs = gdf.crs
    log.info("  %s points — CRS : %s", f"{len(gdf):,}", crs)

    if "correction_appliquee" in gdf.columns:
        n_corr = (gdf["correction_appliquee"].astype(str).str.strip() != "").sum()
        log.info("  Points avec label corrigé : %s (%.2f%%)", f"{n_corr:,}", n_corr/len(gdf)*100)
    log.info("  Distribution %s :\n%s", class_col, gdf[class_col].value_counts().to_string())
    if "source" in gdf.columns:
        src = gdf.groupby("source").size().reset_index(name="n")
        src["pct"] = src["n"] / len(gdf) * 100
        log.info("  Sources :\n%s", src.to_string(index=False))

    #forcer la colonne cible en string propre
    gdf[class_col] = (
        gdf[class_col]
        .astype(str)
        .str.replace(r"\.0$", "", regex=True)
        .str.strip()
    )

    # ── 1b. Exclusion explicite de classes ───────────────────────────────────
    # Classes retirées en amont du filtre minoritaire/balancing/IF, pour une
    # raison structurelle documentée (concentration géographique, résolution
    # mixed-pixel...) et non parce que leur bruit de label serait élevé —
    # cf. "exclude_labels" côté training_rf pour la même liste de classes.
    exclude_classes = [str(c) for c in cfg.get("exclude_classes", [])]
    if exclude_classes:
        mask_excl = gdf[class_col].isin(exclude_classes)
        n_excl = int(mask_excl.sum())
        log.info(
            "[1b] Classes exclues explicitement (%s) : %s points retirés",
            ", ".join(exclude_classes), f"{n_excl:,}"
        )
        gdf = gdf[~mask_excl].reset_index(drop=True)

    # ── 2. Sélection des colonnes ────────────────────────────────────────────
    log.info("[2] Détection des variables prédictives")
    features = detect_feature_cols(
        gdf,
        first_col=cfg.get("first_feature_col", ""),
        last_col =cfg.get("last_feature_col",  ""),
        class_col=class_col,
    )

    # --- export pour training_rf (keep_only_features) ---
    features_path = Path(cfg["output_csv"]).parent / "features_used.json"
    with open(features_path, "w", encoding="utf-8") as f:
        json.dump(features, f, ensure_ascii=False, indent=2)
    log.info("  Liste des features exportée : %s", features_path)

    TRACABILITY_COLS = ["source", "_source_file",
                        "correction_appliquee", "correction_priorite", "her1_code"]
    tracability = [c for c in TRACABILITY_COLS if c in gdf.columns]
    labels      = [c for c in classes_col if c in gdf.columns]
    cols_keep   = list(dict.fromkeys(labels + tracability + coord_cols + features))

    gdf["geometry.x"] = gdf.geometry.x
    gdf["geometry.y"] = gdf.geometry.y
    gdf = gdf[[c for c in cols_keep if c in gdf.columns]]

    # dropna sur features uniquement
    nan_mask = gdf[features].isna().any(axis=1)
    if nan_mask.sum() > 0:
        log.info("  Points supprimés pour NaN dans les features : %s", f"{nan_mask.sum():,}")
    gdf = gdf[~nan_mask].reset_index(drop=True)
    log.info("  Après suppression NaN : %s points", f"{len(gdf):,}")

    # Snapshot pour le rapport [3] (taux de suppression par tuile) et le
    # résumé global [7] : la population de départ AVANT tout filtre/balancing/IF.
    gdf_brut_avant_tout = gdf.copy()
    vc_brut = gdf_brut_avant_tout[class_col].value_counts()

    # ── 2b. Mise à l'écart des tuiles validées par expert ────────────────────
    # Ces points sont exemptés du filtre minoritaires et du balancing cap,
    # mais resteront soumis à l'Isolation Forest (réinjectés avant la section [5]).
    validated_files = set(cfg.get("validated_source_files", []))
    if validated_files and "_source_file" in gdf.columns:
        mask_validated = gdf["_source_file"].isin(validated_files)
        gdf_validated = gdf[mask_validated].copy()
        gdf = gdf[~mask_validated].reset_index(drop=True)
        log.info("[2b] Tuiles validées mises à l'écart (exemptées filtre+balancing) : %s points",
                 f"{len(gdf_validated):,}")
        for sf, n in gdf_validated["_source_file"].value_counts().items():
            log.info("     %30s : %s", sf, f"{n:,}")
    else:
        gdf_validated = gdf.iloc[0:0].copy()
        if validated_files:
            log.warning("[2b] 'validated_source_files' défini mais colonne '_source_file' absente.")

    # ── 3. Filtre classes minoritaires ───────────────────────────────────────
    log.info("[3] Filtre classes minoritaires")
    vc_all = gdf[class_col].value_counts().sort_index()
    filt_thr, filt_meth = compute_minority_threshold(
        vc_all, cfg["minority_filter_mode"],
        int(cfg["minority_filter_threshold_manual"]),
        float(cfg["minority_filter_quantile"]),
    )
    log.info("  Seuil : %s = %s", filt_meth, filt_thr)
    plot_class_distribution(vc_all, "Distribution — avant filtre", figures_dir,
                            "distrib_avant_filtre.png", top_n)

    minority_classes = set(vc_all[vc_all <  filt_thr].index.tolist())
    majority_classes = set(vc_all[vc_all >= filt_thr].index.tolist())
    log.info("  KEPT : %d | DROPPED : %d", len(majority_classes), len(minority_classes))
    plot_minority_pie(pd.DataFrame({
        "classe": list(minority_classes),
        "effectif_avant_if": [int(vc_all.get(c, 0)) for c in minority_classes],
        "statut_filtre": "DROPPED",
    }), figures_dir)

    # ── Équilibrage ───────────────────────────────────────────────────────────
    # balancing_stats trace, PAR CLASSE, l'effectif avant/après balancing --
    # absent du rapport v5 (cf. changelog en tête de module).
    balancing_cap = int(cfg.get("balancing_cap", 0))
    balancing_rs  = int(cfg.get("balancing_random_state", 42))
    gdf_majority  = gdf[gdf[class_col].isin(majority_classes)]
    balancing_stats: dict[str, tuple[int, int]] = {}

    if balancing_cap > 0:
        log.info("  Équilibrage : cap = %s", f"{balancing_cap:,}")
        parts = []
        cap_pc = cfg.get("balancing_cap_per_class", {})
        for clas_b, grp in gdf_majority.groupby(class_col, group_keys=False):
            cap_class = int(cap_pc.get(str(clas_b).strip(), balancing_cap))
            n = len(grp); keep = min(n, cap_class)
            balancing_stats[str(clas_b)] = (n, keep)
            kept = sample_stratified_by_tier(grp, keep, cfg, balancing_rs) if keep < n else grp
            parts.append(kept)
            if keep < n:
                tier_counts = kept["source"].map(lambda s: get_tier_for_source(s, cfg)).value_counts().sort_index()
                log.info("    %s — répartition retenue par tier : %s", clas_b, dict(tier_counts))
        gdf_balanced = pd.concat(parts, ignore_index=True)
        balancing_method = f"cap_{balancing_cap}"
    else:
        min_n = int(gdf_majority[class_col].value_counts().min())
        log.info("  Équilibrage : minimum absolu = %s", f"{min_n:,}")
        parts = []
        for clas_b, grp in gdf_majority.groupby(class_col, group_keys=False):
            balancing_stats[str(clas_b)] = (len(grp), min_n)
            parts.append(grp.sample(min_n, random_state=balancing_rs))
        gdf_balanced = pd.concat(parts, ignore_index=True)
        balancing_method = f"min_absolu_{min_n}"

    n_perdu_balancing_total = sum(a - b for a, b in balancing_stats.values())
    log.info("  Perte totale due au balancing (hors tuiles validées, hors IF) : %s points",
              f"{n_perdu_balancing_total:,}")

    # Réinjection des tuiles validées : elles intègrent l'IF par classe,
    # y compris pour leurs classes minoritaires, sans plafonnement.
    if len(gdf_validated) > 0:
        # Aligner les colonnes sur gdf_balanced (mêmes labels/features/coords)
        common_cols = [c for c in gdf_balanced.columns if c in gdf_validated.columns]
        gdf_work = pd.concat(
            [gdf_balanced[common_cols], gdf_validated[common_cols]],
            ignore_index=True
        )
        log.info("  Réinjection tuiles validées : +%s points → %s points soumis à l'IF",
                  f"{len(gdf_validated):,}", f"{len(gdf_work):,}")
    else:
        gdf_work = gdf_balanced.copy()

    # ── 4. Seuil IF ──────────────────────────────────────────────────────────
    log.info("[4] Isolation Forest — contamination différenciée")
    vc_work = gdf_work[class_col].value_counts().sort_index()
    if_thr, if_meth = compute_minority_threshold(
        vc_work, cfg["if_min_pts_mode"],
        int(cfg["if_min_pts_manual"]), float(cfg["if_min_pts_quantile"]),
    )
    log.info("  Seuil IF : %s = %s", if_meth, if_thr)
    plot_contamination_rates(
        {str(c): get_contamination_for_class(c, cfg) for c in sorted(vc_work.index)},
        figures_dir
    )

    # ── 5. IF par classe ─────────────────────────────────────────────────────
    report_rows = []
    cleaned_list = []

    for clas, group in gdf_work.groupby(class_col):
        n_avant = len(group)
        contamination = get_contamination_for_class(clas, cfg)
        cont_src = "per_class" if str(clas).strip() in contamination_pc else "global"

        # effectifs bruts / balancing pour cette classe, quand connus
        n_brut = int(vc_brut.get(clas, n_avant))
        n_av_bal, n_ap_bal = balancing_stats.get(str(clas), (n_avant, n_avant))

        if not all(f in group.columns for f in features):
            log.warning("  Classe %s : features manquantes → ignorée.", clas)
            continue

        if n_avant < if_thr:
            log.info("  Classe %6s : %5s pts < seuil → IF non appliqué", clas, f"{n_avant:,}")
            cleaned_list.append(group)
            n_apres_if = n_avant
            n_out = 0
        else:
            cleaned = detect_outliers_isolation_forest(group.copy(), features, contamination)
            n_apres_if = len(cleaned); n_out = n_avant - n_apres_if
            log.info("  Classe %6s : %5s → %5s (%4s outliers, %.1f%%) [contam=%.2f%%, src=%s]",
                     clas, f"{n_avant:,}", f"{n_apres_if:,}", f"{n_out:,}",
                     n_out/n_avant*100, contamination*100, cont_src)
            cleaned_list.append(cleaned)

        pct_perdu_total = round(100 * (n_brut - n_apres_if) / n_brut, 1) if n_brut else 0.0
        report_rows.append(dict(
            classe=clas,
            effectif_brut_avant_tout=n_brut,
            effectif_avant_balancing=n_av_bal, effectif_apres_balancing=n_ap_bal,
            n_perdu_balancing=n_av_bal - n_ap_bal,
            effectif_avant_if=n_avant, effectif_apres_if=n_apres_if,
            seuil_filtre=filt_thr, methode_filtre=filt_meth, balancing_method=balancing_method,
            statut_filtre="KEPT", if_applique=(n_avant >= if_thr), n_outliers_if=n_out,
            contamination_used=contamination, contamination_source=cont_src,
            pct_perdu_total=pct_perdu_total,
        ))

    classes_in_work = set(gdf_work[class_col].unique())
    for clas in minority_classes:
        if clas in classes_in_work:
            continue  # réintroduite via une tuile validée → traitée par l'IF
        n_brut = int(vc_brut.get(clas, 0))
        report_rows.append(dict(
            classe=clas,
            effectif_brut_avant_tout=n_brut,
            effectif_avant_balancing=None, effectif_apres_balancing=None, n_perdu_balancing=None,
            effectif_avant_if=n_brut, effectif_apres_if=0,
            seuil_filtre=filt_thr, methode_filtre=filt_meth, balancing_method=balancing_method,
            statut_filtre="DROPPED", if_applique=False, n_outliers_if=0,
            contamination_used=None, contamination_source="n/a",
            pct_perdu_total=100.0,
        ))

    # ── 6. Rapport CSV (par classe) ──────────────────────────────────────────
    report_df = pd.DataFrame(report_rows).sort_values(
        ["statut_filtre", "effectif_brut_avant_tout"], ascending=[True, False]
    )
    report_path = out_dir_path / "filter_report_detect_outliers.csv"
    report_df.to_csv(str(report_path), index=False, encoding="utf-8")
    log.info("[6] Rapport par classe : %s", report_path)
    log.info("    Points traités (bruts) : %s", f"{report_df['effectif_brut_avant_tout'].sum():,}")
    log.info("    Perdus balancing       : %s",
              f"{report_df['n_perdu_balancing'].fillna(0).astype(int).sum():,}")
    log.info("    Outliers retirés (IF)  : %s", f"{report_df['n_outliers_if'].sum():,}")
    log.info("    Points conservés final : %s", f"{report_df['effectif_apres_if'].sum():,}")

    # Classes finissant très réduites malgré un statut KEPT (survécues au
    # filtre minoritaire mais écrasées ensuite par balancing+IF) -- signal à
    # vérifier avant training si le nombre final est trop faible pour un RF.
    kept_faibles = report_df[
        (report_df["statut_filtre"] == "KEPT") & (report_df["effectif_apres_if"] < if_thr)
    ]
    if not kept_faibles.empty:
        log.warning(
            "    ⚠ %d classe(s) KEPT terminent sous le seuil IF (%s) après balancing+IF -- "
            "à vérifier avant l'entraînement :\n%s",
            len(kept_faibles), if_thr,
            kept_faibles[["classe", "effectif_brut_avant_tout", "effectif_apres_if"]].to_string(index=False)
        )

    # ── 7. Export ─────────────────────────────────────────────────────────────
    gdf_cleaned = pd.concat(cleaned_list, ignore_index=True)
    gdf_cleaned["geometry"] = gpd.points_from_xy(
        gdf_cleaned["geometry.x"], gdf_cleaned["geometry.y"]
    )
    gdf_cleaned = gpd.GeoDataFrame(gdf_cleaned, geometry="geometry", crs=crs)

    gdf_cleaned.to_file(cfg["output_gpkg"], driver="GPKG")
    log.info("✅ GPKG    : %s", cfg["output_gpkg"])

    gdf_cleaned.drop(columns=["geometry"], errors="ignore").to_csv(
        cfg["output_csv"], index=False)
    log.info("✅ CSV     : %s", cfg["output_csv"])

    if cfg.get("output_parquet"):
        Path(cfg["output_parquet"]).parent.mkdir(parents=True, exist_ok=True)
        gdf_cleaned.drop(columns=["geometry"], errors="ignore").to_parquet(
            cfg["output_parquet"], index=False)
        log.info("✅ Parquet : %s", cfg["output_parquet"])

    # ── 8. Distribution finale + rapport par tuile + résumé ─────────────────
    log.info("[8] Diagnostics de qualité du résultat")

    vc_final = gdf_cleaned[class_col].value_counts().sort_index()
    plot_class_distribution(vc_final, "Distribution — après nettoyage complet",
                            figures_dir, "distrib_apres_nettoyage.png", top_n)

    tile_report = build_tile_removal_report(gdf_brut_avant_tout, gdf_cleaned, tile_alert_ratio)
    if not tile_report.empty:
        tile_report_path = out_dir_path / "diag_suppression_par_tuile.csv"
        tile_report.to_csv(str(tile_report_path), index=False, encoding="utf-8")
        log.info("  Rapport par tuile : %s (%d tuiles)", tile_report_path, len(tile_report))

    n_brut_total = len(gdf_brut_avant_tout)
    n_final_total = len(gdf_cleaned)
    summary = {
        "timestamp": timestamp,
        "input_file": cfg["input_file"],
        "n_points_avant_nettoyage": int(n_brut_total),
        "n_points_apres_nettoyage": int(n_final_total),
        "pct_points_conserves": round(100 * n_final_total / n_brut_total, 2) if n_brut_total else None,
        "n_classes_avant": int(gdf_brut_avant_tout[class_col].nunique()),
        "n_classes_finales": int(gdf_cleaned[class_col].nunique()),
        "n_classes_dropped_minority": len(minority_classes) - len(minority_classes & classes_in_work),
        "seuil_filtre_minoritaire": {"methode": filt_meth, "valeur": filt_thr},
        "seuil_if": {"methode": if_meth, "valeur": if_thr},
        "balancing_method": balancing_method,
        "n_points_perdus_balancing_total": int(n_perdu_balancing_total),
        "n_points_supprimes_if_total": int(report_df["n_outliers_if"].sum()),
        "n_classes_kept_sous_seuil_apres_nettoyage": int(len(kept_faibles)),
        "n_tuiles_taux_suppression_eleve": (
            int(tile_report["alerte_taux_eleve"].sum()) if not tile_report.empty else None
        ),
    }
    summary_path = out_dir_path / f"detect_outliers_summary_{timestamp}.json"
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
    log.info("  Résumé global : %s", summary_path)
    log.info("  %.1f%% des points conservés (%s → %s) | %d classe(s) finales | "
              "%d classe(s) écartées (minoritaires) | %d classe(s) KEPT sous le seuil final",
              summary["pct_points_conserves"] or 0, f"{n_brut_total:,}", f"{n_final_total:,}",
              summary["n_classes_finales"], summary["n_classes_dropped_minority"],
              summary["n_classes_kept_sous_seuil_apres_nettoyage"])

    log.info("=== Terminé — fichier prêt pour dataset_quality / training_rf ===")
    return gdf_cleaned


# ─────────────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", "-c", default="detect_outliers_config.json")
    args = parser.parse_args()
    main(load_config(args.config))
