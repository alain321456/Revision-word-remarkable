# Pipeline VLM local (Ollama) — plan d'intégration

Branche `vlm-local` du projet `Revision-word-remarkable` : essayer une lecture des marques par **modèles vision locaux 7B–8B**
(Ollama) au lieu de Claude, et les **comparer** sur un banc d'essai. L'idée : un pipeline découplé par **contrats JSON** ;
Python fait toute la géométrie et l'écriture Word, l'IA locale ne reçoit que de petites tâches visuelles (un paragraphe à la fois).

État : **V1 à V4 et V6 faites** (banc d'essai complet + moteur `AI_ENGINE=ollama` dans l'application). Reste : essais réels sur le PC, V5. Rien n'est encore branché à la boucle de l'application (prévu : V-D3).

```
[documents/X.docx] + [retour annoté .pdf]   (ou une version déjà traitée : data/versions/<code>/v<n>/)
        │
        ▼  s01_extract  (Python pur)            ──► work/<run>/manifest.json + work/<run>/slices/*.png
        ▼  s02_infer    (Ollama, un fichier par modèle) ──► work/<run>/predictions/raw_<modele>.json
        ▼  s03_postprocess (Python pur)          ──► work/<run>/predictions/clean_<modele>.json  (+ plan_<modele>.json)
        ├──► s04_benchmark (vs gold_standard.json) ──► work/<run>/benchmark_report.md / .csv
        └──► s04_apply_docx (apply.apply_plan)     ──► output/<document>_revise_<modele>.docx
```

Commande prévue : `python -m app.vlm <extract|infer|post|bench|apply> --run work/<nom>` (voir `app/vlm/__main__.py`).
Chaque étape ne lit que la sortie de la précédente : changer de modèle ou de prompt ne relance que `infer` et la suite.

## 1. Ce qui est réutilisé du projet (ne pas réécrire)

| Besoin de la spécification | Déjà dans le code | Remarque |
|---|---|---|
| Texte imprimé + positions (PyMuPDF `get_text`) | `pdf_ops/pagemap.py` (pypdfium2) : lignes ↔ ¶ ↔ étendue de caractères | pas de PyMuPDF (licence AGPL, nouvelle dépendance) |
| Tracés manuscrits (PyMuPDF `get_drawings`) | `ink.py` (différence d'images, couleur) ; `tablet_fetch.py` (traits **vectoriels** exacts via rmscene) | les traits rmscene sont meilleurs que `get_drawings` |
| Pages envoyées ↔ pages revenues | `interpret.match_pages` (code REV en pied de page) | |
| Identifiant de paragraphe du .docx | index de la « vue acceptée » (`docx_ops/textmodel.py`, `paras.json`) | même index que `pagemap` |
| Rognage 200 ppp | `ink.crop`, `pagemap.render` | à étendre : rognage par **paragraphe** + marges |
| Validation des ancres | `docx_ops/tracked.locate` (normalisation casse/apostrophes/espaces) | + tolérance floue (s03) |
| Track Changes `w:ins`/`w:del` + commentaires | `apply.apply_plan` (auteur, date, sauvegarde, « ⚠ À vérifier ») | s04b = adaptateur vers `plan.json` |

## 2. Contrats (`app/vlm/contracts.py`, pydantic)

- **manifest.json** — `Manifest` : document, PDF, liste de `Slice` = un paragraphe annoté : `id` (`p3-P12`), `page`, `para`
  (index vue acceptée), `text` (texte imprimé du paragraphe), `lines` (id, start, end), `box` (points), `marks`
  (id, couleur, boîte), `image` (`slices/p3-P12.png`). Les paragraphes sans encre ne sont **pas** dans le manifeste.
- **raw_<modele>.json** — `RawPrediction` : modèle, prompt (empreinte), par tranche : réponse brute, JSON lu ou erreur,
  `latency_s`, `eval_count` / `prompt_eval_count` (renvoyés par Ollama), mémoire si mesurable.
- **Opérations atomiques du VLM** — `VlmOp` : `delete`, `replace`, `insert_before`, `insert_after`, `flag_arrow`,
  `uncertain` (spécification) + **`comment`** (encre bleue : le code de couleurs §5 du projet l'exige). Champs :
  `target` (texte imprimé visé), `text` (manuscrit), `anchor`, `confidence` (0–1), `note`.
- **clean_<modele>.json** — `CleanPrediction` : opérations validées (ancre trouvée, lexique appliqué) ou rétrogradées en
  avertissement (`status = warning`, raison) ; jamais supprimées en silence.
- **gold_standard.json** — `Gold` : pour chaque tranche, les opérations attendues (même format `VlmOp`), saisies à la main
  sur 2–3 pages de référence.

Correspondance vers le `plan.json` existant (s03 → s04b) :

| VLM | plan.json (`apply.py`) |
|---|---|
| `delete` | `supprimer` (cible) |
| `replace` | `remplacer` (cible, texte) |
| `insert_before` / `insert_after` | `inserer` (ancre, position `avant` / `apres`, texte) |
| `comment` | `commentaire` |
| `flag_arrow`, `uncertain`, confiance < `min_confidence`, conflit, ancre introuvable | `a_verifier` (raison + image de la tranche) |

Le déplacement (`deplacer`) et les renvois numérotés (`renvoi`, pages ajoutées) ne sont pas confiés au modèle local au
départ : ils passent par `flag_arrow` → « À vérifier ». À rouvrir si le banc montre qu'un modèle les lit bien.

## 3. Étapes

### s01_extract
1. Pages appariées (`interpret.match_pages`), encre détectée par page (`ink.detect`, ou traits rmscene si le retour vient de la tablette).
2. Chaque marque est rattachée au ¶ dont elle recouvre le plus les lignes (`s01_extract.attach`) ; en marge → ¶ de la
   ligne la plus proche (≤ 36 pt). Plusieurs ¶ recouverts → ¶ principal + `far` (longue flèche, déplacement).
   Aucune ligne de texte proche (en-tête, pied de page, zone vide) → **marque orpheline** (`orphans`, image `pN-Mk.png`).
   Pages ajoutées sur la tablette → `insert_pages` (image `ajout-N.png`), pas envoyées au VLM.
3. Par paragraphe annoté : boîte = union des lignes du ¶ + marques rattachées + marges (défaut 28 pt, réglable) ;
   rendu 200 ppp ; **cadre fin** autour du ¶ cible (couleur de guide verte `ink.GUIDE`, jamais une couleur de stylo).
4. Écrit `manifest.json` + `slices/*.png`. Aucun appel IA.

### s02_infer
- Client Ollama en **HTTP direct** (`app/llm/ollama.py`, urllib, proxys du système ignorés : Ollama est local) :
  `POST /api/chat` sans flux, tranche en base64 (côté long ramené à `image_max_side` = 1344 px), `format` = schéma JSON
  de `VlmAnswer`, `options` = `defaults` + options du modèle (température 0, `num_ctx`, `seed`), `keep_alive` pour ne pas
  recharger le modèle entre tranches. `GET /api/tags` (modèles installés), `GET /api/ps` (mémoire : totale / carte graphique).
- Demande (`build_request`) = texte imprimé du ¶ entre « » + chaque marque en mots (couleur et sens, « sur le texte »,
  « dans la marge de gauche »…, « s'étend jusqu'à un autre paragraphe ») ; système = `prompts/system_vlm.txt`.
- Lecture tolérante (`parse_answer`) : bloc ```json, liste seule, autre clé que `ops`, opération seule ; chaque opération
  validée à part, les invalides vont dans `rejected` (→ « À vérifier » en s03). JSON illisible : 1 nouvel essai, puis erreur.
- Mesures par tranche : durée réelle, chargement, jetons lus / écrits, nombre d'essais ; par modèle : mémoire.
- Ollama injoignable ou modèle absent : le modèle s'arrête proprement (`error`), les autres continuent ; un modèle non
  installé est ignoré avec « ollama pull … ». Le fichier `raw_<modele>.json` est réécrit après chaque tranche.
- Commande : `python -m app.vlm infer --run work\essai1 [--model qwen2.5vl:7b] [--prompt autre.txt]`.
- Modèles : `config/models.json` (Qwen3-VL 8B, Qwen2.5-VL 7B, MiniCPM-V 8B ; Gemma 3 12B désactivé).

### s03_postprocess
1. **Lexique** (`config/lexicon.json`) sur le texte manuscrit : `exact` (mot pour mot), puis mots de 4 lettres et plus
   proches d'un `terms` (≥ `fuzzy_min`). Chaque changement est noté dans `changes`.
2. **Ancres** : `target` / `anchor` cherchés dans le texte du ¶ (normalisation de `tracked.find_all`) ; plusieurs
   occurrences → celle **sous l'encre** (hauteur des lignes, `SliceLine.y0/y1`) ; aucune → groupe de mots le plus
   proche (`difflib` ≥ `fuzzy_min` = 0,85 : une lettre fausse passe, deux sur onze non), ponctuation non écrite retirée.
   Le texte retenu est **celui du document**, pas celui du modèle.
3. **Cohérence** : confiance < `min_confidence` (0,6), texte manuscrit vide, correction sans encre rouge/noire dans le ¶,
   commentaire sans encre bleue, `flag_arrow`, `uncertain`, opération hors format, réponse illisible → avertissement.
4. **Conflits** : deux corrections qui se chevauchent dans un ¶ (ou une insertion au milieu d'un passage barré, ou deux
   insertions au même point) → les deux en avertissement.
5. **Oublis** : ¶ avec encre mais sans opération, marque longue (`far`) jamais signalée, ¶ non lu, marques orphelines,
   pages ajoutées → avertissement.
6. `clean_<modele>.json` + `plan_<modele>.json` (format `apply.py` : avertissement = `sur: false` avec raison, ou
   `a_verifier` ; ordre = fin du document d'abord, pour qu'une opération ne décale jamais le texte des suivantes).
Commande : `python -m app.vlm post --run work\essai1 [--lexicon autre.json]`.

### s04_benchmark (banc d'essai)
**1. Gold standard** (2–3 pages annotées, une fois) :
`python -m app.vlm gold --run work\essai1 --from-model qwen3-vl:8b` crée `work\essai1\gold_standard.json` avec une
entrée par tranche (image, texte, marques en aide), pré-remplie avec la réponse nettoyée d'un modèle : on **corrige**
au lieu de tout taper (sans `--from-model` : `ops` vides). Pour chaque tranche, en regardant `slices\<id>.png` :
- garder / corriger / supprimer / ajouter les opérations (`delete`, `replace`, `insert_after`, `insert_before`, `comment`,
  `flag_arrow`, `uncertain`), avec `target` / `anchor` copiés **du texte du paragraphe** et `text` = ce qui est écrit ;
- `"ops": []` = encre qui ne demande rien ; retirer une tranche du fichier = ne pas la noter.
Jamais écrasé ensuite (`--force` pour recommencer).

**2. Notes** : `python -m app.vlm bench --run work\essai1` → `benchmark_report.md` + `.csv` (Excel, `;`), meilleur F1 en tête.
Ce qui est noté = ce qui serait écrit dans le Word (opérations « ok » après s03) ; les « À vérifier » sont comptés à part.
Appariement : même tranche, même sorte, même endroit (recouvrement ≥ 50 % ; insertion à 3 caractères près), un pour un.
- **F1 / précision / rappel** : opération correcte = bon endroit + bon texte (CER ≤ 10 %) — le score principal ;
- **ratures** : rappel / précision des mots barrés (suppression ou remplacement confondus) ;
- **CER manuscrit** : moyenne sur les remplacements, insertions, commentaires appariés ;
- **flèches/doutes signalés** : `flag_arrow` / `uncertain` du gold dont la tranche a reçu un « À vérifier » ;
- **JSON valide**, **ancrage** (opérations du modèle retrouvées dans le paragraphe), **s/tranche** (moyenne, médiane),
  **Go sur la carte graphique** ;
- **écarts** par modèle : attendu / lu, manqué, **en trop (écrit dans le Word)**.

### s04_apply_docx
`plan_<modele>.json` → `apply.apply_plan` sur une **copie** : `output\<document>_revise_<modele>.docx` + `.json`
(compteurs, détail). Auteur des modifications `reMarkable-AI (<modele>)`, commentaires bleus `Commentaire (reMarkable)`,
« ⚠ À vérifier » `Agent révision` (raison, lecture, image de la tranche). Le Word source n'est jamais écrit.
Commande : `python -m app.vlm apply --run work\essai1 --docx documents\X.docx` (sans `--docx` : essai sur la copie
d'affichage de la version).

## 4. Décisions (2026-12-20, avec l'utilisateur)

- **V-D1 Dépendances : aucune nouvelle.** urllib pour Ollama, `difflib` au lieu de `rapidfuzz`, JSON au lieu de YAML
  (`config/models.json`), pypdfium2 au lieu de PyMuPDF.
- **V-D2 Matériel : modèles 7B–8B** (Qwen3-VL 8B, Qwen2.5-VL 7B, MiniCPM-V 8B) ; Gemma 3 12B reste désactivé.
- **V-D3 Intégration : oui.** Une fois le banc fait, nouveau moteur **`AI_ENGINE=ollama`** dans la boucle : `interpret.analyze`
  appelle s01 → s02 (modèle retenu, `OLLAMA_MODEL`) → s03 et écrit le même `plan.json` ; `apply.py`, la copie
  d'affichage et l'envoi ne changent pas. Ollama absent ou lent → état `ERREUR` + bouton, comme Claude (jamais de plantage).
  Les pages ajoutées (renvois) restent lues par Claude si disponible, sinon « À vérifier ».
- **V-D4 Langue des opérations :** noms anglais (`delete`…) dans le contrat VLM, prompt en français.
- **V-D5 Dépôt :** branche `vlm-local` du même dépôt ; fusion dans `main` une fois un modèle retenu.

## 5. Jalons

- **V0** — contrats + configuration + squelette (fait) ; tests des contrats.
- **V1** — `s01_extract` (fait, 4 tests : export LibreOffice + traits simulés). Reste à le passer sur un **vrai retour** :
  `.venv\Scripts\python -m app.vlm extract --run work\essai1 --version-dir data\versions\<code>\v<n>`
  (prend le dernier `retour-*\returned.pdf`, ou `--pdf`) puis regarder `work\essai1\slices\*.png`.
- **V2** — `s02_infer` + `app/llm/ollama.py` (fait, 11 tests : Ollama simulé + vrai serveur HTTP local). Sur le PC :
  installer Ollama, `ollama pull qwen3-vl:8b`, `ollama pull qwen2.5vl:7b`, `ollama pull minicpm-v:8b`, puis
  `.venv\Scripts\python -m app.vlm infer --run work\essai1` après `extract`.
- **V3** — `s03_postprocess` + `s04_apply_docx` (fait, 7 tests dont la chaîne complète PDF → Word avec Ollama simulé).
- **V4** — `gold` (modèle pré-rempli) + `bench` (fait, 4 tests : deux modèles simulés). Sur le PC : saisir le gold
  de 2–3 pages, lancer `bench` ; premier rapport comparatif.
- **V5** — choix du modèle et du prompt.
- **V6** — moteur `AI_ENGINE=ollama` (fait, 4 tests : tour complet, Ollama coupé puis « Relancer », retour sans encre).
  `app/vlm/engine.py` : `analyze()` = s01 → s02 (`OLLAMA_MODEL`, défaut = premier modèle activé) → s03 → `plan.json`
  (même format) ; la boucle l'appelle à la place de `interpret.analyze`. Fichiers de travail dans `retour-<id>\vlm\`
  (réutilisables par le banc : `python -m app.vlm bench --run data\versions\<code>\v<n>\retour-<id>\vlm`) ; images des
  tranches copiées à côté de `plan.json` (`pN-PK.png`, servies par la fenêtre). Pages ajoutées : Claude s'il est
  disponible (clé ou Claude Code), sinon « À vérifier ». Réglages `.env` : `AI_ENGINE=ollama`, `OLLAMA_MODEL`, `OLLAMA_URL`.
