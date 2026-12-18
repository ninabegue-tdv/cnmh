# cartoMH — pipeline des échantillons de référence

Scripts constituant la chaîne de traitement des **échantillons de référence**
(données de labels + variables prédictives) du projet cartoMH — cartographie
nationale des habitats de milieux humides (France métropolitaine), menée par
la Tour du Valat.

Ce dépôt couvre uniquement le sous-ensemble « échantillons de référence » de
la pipeline (collecte, harmonisation, correction, patch, sampling,
détection des outliers). Il ne couvre pas les étapes amont (volet 1,
pré-localisation) ni aval (entraînement du modèle, prédiction nationale,
indicateurs fonctionnels du volet 3).

## Licence

Le code de ce dépôt est distribué sous licence MIT (voir [LICENSE](LICENSE)).
Cette licence porte uniquement sur le code source écrit pour ce projet ;
elle ne s'étend pas aux données ni aux jeux de données tiers utilisés en
entrée (INPN, RPG, BD TOPO, WorldClim, Copernicus VPP, etc.), dont les
conditions de réutilisation propres continuent de s'appliquer (voir
`NOTICE_construction.md`, section « Licences des données »).

## Pipeline couverte

```
cartoMH_ref_lib.py                 (bibliothèque partagée — fonctions communes)
step1_harmonize_sources.py         Harmonisation des sources vers EUNIS niv1/niv2/niv3
step2_apply_crosswalk_export.py    Intégration INPe, crosswalk EUNIS → CLC-Ramsar, export par tuile
step3_build_crosswalk.py           Construction/révision du crosswalk EUNIS → CLC-Ramsar
correct_labels_her1_primary.py     Correction des labels par hydroécorégion (HER1)
patch_post_correction.py           Intégration OFB + remplacement des tuiles validées à dire d'expert
sampling_from_patched.py           Échantillonnage des rasters (variables prédictives) sur les points
detect_outliers_clc_ramsar.py      Filtrage classes minoritaires, équilibrage, détection des outliers (Isolation Forest)
```

Chaque script est autonome et s'exécute en ligne de commande (`--help` pour
la liste des arguments). Les chemins locaux et les identifiants propres à
l'environnement de la Tour du Valat ont été retirés et remplacés par des
arguments obligatoires — voir `NOTICE_construction.md` pour le détail des
changements apportés à chaque fichier avant publication.

## Installation

```bash
python -m venv .venv
source .venv/bin/activate  # ou .venv\Scripts\activate sous Windows
pip install -r requirements.txt
```

## Données

Aucune donnée n'est fournie dans ce dépôt : sources terrain (INPN, RPG, BD
TOPO...), couches de référence (HER1, grille des tuiles, crosswalks),
quadrats de validation OFB et rasters de variables prédictives restent
internes au projet ou soumis aux licences de leurs producteurs respectifs.
Un exemple de configuration est fourni dans `config/detect_outliers_config.example.json`.

## Documentation complémentaire

Voir [`NOTICE_construction.md`](NOTICE_construction.md) pour : la liste des
modifications apportées à chaque script avant publication (chemins en dur
retirés, aucune autre modification de logique), les dépendances, et les
points de vigilance avant diffusion externe.
