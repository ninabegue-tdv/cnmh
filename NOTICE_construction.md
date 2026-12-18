# Notice de construction — dépôt GitHub « échantillons de référence » (cartoMH)

## Synthèse

- **Objet** : préparer pour publication GitHub le sous-ensemble de la
  pipeline cartoMH correspondant aux « échantillons de référence » (étapes
  1 à 4, 8 fichiers), à l'exclusion du reste du projet (70+ fichiers au
  total dans le Project).
- **Périmètre retenu** : `cartoMH_ref_lib.py`, `step1_harmonize_sources.py`,
  `step2_apply_crosswalk_export.py`, `step3_build_crosswalk.py`,
  `correct_labels_her1_primary.py`, `patch_post_correction.py`,
  `sampling_from_patched.py`, `detect_outliers_clc_ramsar.py` — plus un
  exemple de configuration (`config/detect_outliers_config.example.json`).
- **Modification principale** : retrait systématique des chemins locaux en
  dur (lettres de lecteur `D:\`, `E:\`, dossiers internes TdV) et remplacement
  par des arguments de ligne de commande, la plupart obligatoires. Aucune
  autre modification de logique métier n'a été apportée : les algorithmes,
  règles de correction, seuils et comportements sont identiques à la version
  interne.
- **Aucun secret** (clé API, mot de passe, jeton) n'a été trouvé dans les 8
  fichiers passés en revue.
- **Point de vigilance avant diffusion** : les noms de fichiers cités dans
  la description de haut niveau du Project (`VF_traitement_points_v...py`,
  `sampling.py`, `correct_labels_her1_primary_v2.py`,
  `detect_outliers_clc_ramsar_v3.py`) sont obsolètes — la pipeline a été
  refactorée en un flux `cartoMH_ref_lib.py` + `step1/2/3` depuis. À mettre à
  jour dans la documentation interne (notes méthodologiques) si ce n'est pas
  déjà fait.
- **Visibilité du repository et titulaire de la licence** : le code
  appartenant vraisemblablement à la Tour du Valat (travail réalisé dans le
  cadre du contrat de travail), le `LICENSE` fourni indique « Copyright (c)
  2026 Tour du Valat » à titre d'hypothèse — à confirmer avec ta hiérarchie
  avant publication effective, de même que le choix d'un repository privé
  ou public et celui d'un compte institutionnel plutôt que personnel.

## Détail des modifications par fichier

### `cartoMH_ref_lib.py`
Aucune modification. Ce fichier ne contient aucun chemin en dur : toutes les
localisations de fichiers proviennent du catalogue Excel
(`ech_de_ref_catalog_centralise.xlsx`) ou d'arguments de fonction. Seul le
nom de fichier a été simplifié (`cartoMH_ref_lib_v2.py` → `cartoMH_ref_lib.py`).

### `step1_harmonize_sources.py`
- `--wd` : passé de `default=r"D:/cartoMH/ech_de_ref"` à `required=True`.
- Constante `DEMANDE4348_DIR` (chemin `E:\02_PROJETS\cartoMH\...`) retirée et
  remplacée par un argument optionnel `--demande-4348-dir`, utilisé
  uniquement en repli si le catalogue ne fournit pas `demande4348_path`.
- Docstring d'usage et commentaire Spyder (`runfile(...)`) généricisés.
- Logique des 9 branches de sources (INPN polygones/points, CBN, RPG, BD
  TOPO végétation, demande_4348, zh_selune, tourbieres_ddt_cen, demande_202)
  et du bloc de fusion/export final : **inchangée**.

### `step2_apply_crosswalk_export.py`
- `--wd` : passé de `default=r"D:/cartoMH/ech_de_ref"` à `required=True`.
- Docstring d'usage et commentaire Spyder (`runfile(...)`) généricisés.
- Logique (chargement sortie step1, intégration INPe, application du
  crosswalk, restauration des codes CLC natifs INPe, filtrage classes
  minoritaires, export par tuile) : **inchangée**.

### `step3_build_crosswalk.py`
Aucun chemin en dur dans les arguments (tous `default=None`, résolus via
`--config` ou CLI). Seul le commentaire d'exemple Spyder a été généricisé.
Logique : **inchangée**.

### `correct_labels_her1_primary.py` (anciennement `correct_labels_her1_primary_v1.py`)
Refactoring plus substantiel : le fichier original définissait
`INPUT_DIR`, `RULES_FILE`, `HER1_FILE`, `CROSSWALK_PATH`,
`OUTPUT_CSV`/`OUTPUT_GPKG` comme constantes de module avec des chemins
`D:\` et `E:\` en dur. Converti en `argparse` avec `--input-dir`,
`--rules-file`, `--her1-file`, `--crosswalk-path` obligatoires, et
`--output-csv`/`--output-gpkg` optionnels (dérivés de `--input-dir` par
défaut). Les fonctions (`load_rules`, `load_primary_classes_from_crosswalk`,
`load_tiles`, `spatial_join_her1`, `apply_correction_rules`,
`generate_report`, `save_output`) étaient déjà paramétrées par argument :
seul `main()` a été réécrit pour construire ces valeurs depuis les
arguments CLI au lieu des globales. Logique métier : **inchangée**.

### `patch_post_correction.py` (anciennement `patch_post_correction_v5.py`)
Même type de refactoring que ci-dessus, sur un fichier plus long (5
opérations : intégration OFB, remplacement des tuiles validées,
homogénéisation du schéma, diagnostics classes nouvelles/rares, diagnostic
de cohérence expert vs base). Chemins convertis en arguments CLI :
`--input-gpkg`, `--output-gpkg`, `--output-csv`, `--validated-tiles-dir`,
`--validated-tiles-mapping` (optionnel, dérivé du dossier par défaut),
`--ofb-shp`, `--crosswalk-path`, `--tiles-gpkg` (optionnel),
`--min-samples-diag`. `process_all_validated_tiles` et `replace_tile`
prenaient déjà ces éléments en paramètres explicites ; seule la valeur par
défaut de `tiles_gpkg_path` (auparavant la constante globale `TILES_GPKG`)
a été changée en `None`, à fournir explicitement par l'appelant. Logique
métier (dédoublonnage géométrique, réassignation à la grille officielle,
tous les diagnostics) : **inchangée**.

### `sampling_from_patched.py` (anciennement `sampling_from_patched_v2.py`)
Déjà entièrement piloté par `argparse` avec arguments obligatoires
(`--input`, `--rasters-dir`, `--out-dir`) : aucun chemin en dur n'était
réellement utilisé à l'exécution. Les constantes `DEFAULT_INPUT`,
`DEFAULT_RASTERS`, `DEFAULT_OUT_DIR` (non utilisées dans le code, simple
documentation de ce à quoi ressemblerait un run sans CLI) ont été retirées
pour ne pas laisser de chemins locaux dans le dépôt. Commentaires
d'exécution Spyder en fin de fichier généricisés. Logique : **inchangée**.

### `detect_outliers_clc_ramsar.py` (anciennement `detect_outliers_clc_ramsar_v11.py`)
Entièrement piloté par un fichier de configuration JSON externe
(`--config`), lui-même sans chemin en dur dans le code. Seul le commentaire
d'exemple d'exécution Spyder (qui citait un chemin `D:/cartoMH/...`) a été
généricisé. Les noms de fichiers de sortie historiquement suffixés par
version (`filter_report_detect_outliers_v8.csv`,
`diag_suppression_par_tuile_v8.csv`) ont été renommés sans suffixe de
version, pour rester cohérents dans le temps. Logique : **inchangée**.

### `config/detect_outliers_config.example.json`
Exemple de fichier de configuration, dérivé de la configuration réelle en
service le 2026-09-22 (valeurs de `contamination_per_class`,
`minority_filter_quantile`, etc. conservées comme exemple réaliste), mais
avec tous les chemins (`input_file`, `output_gpkg`, `output_csv`,
`figures_dir`) remplacés par des chemins génériques `/path/to/...`.

## Dépendances

`requirements.txt` à la racine du dépôt liste les paquets nécessaires à
l'ensemble des 8 scripts : geopandas, pandas, numpy, shapely, openpyxl,
pyogrio, tqdm, pyyaml, rasterio, pyarrow, matplotlib, seaborn, scikit-learn.

## Reste à faire (hors périmètre de cette livraison)

- Les 62 autres fichiers du Project (volet 1, volet 3 indicateurs
  fonctionnels, entraînement RF, prédiction nationale, post-traitements,
  etc.) n'ont pas été examinés ni préparés pour publication.
- Mise à jour des notes méthodologiques internes citant les anciens noms de
  scripts (`VF_traitement_points...`, etc.).
- Confirmation du titulaire du copyright et du mode de publication
  (dépôt privé institutionnel vs public, organisation GitHub TdV ou compte
  personnel) avant toute mise en ligne effective.
