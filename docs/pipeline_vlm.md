# Pipeline VLM local (Ollama) — plan d'intégration

Branche `vlm-local` du projet `Revision-word-remarkable` : essayer une lecture des marques par **modèles vision locaux 7B–8B**
(Ollama) au lieu de Claude, et les **comparer** sur un banc d'essai. L'idée : un pipeline découplé par **contrats JSON** ;
Python fait toute la géométrie et l'écriture Word, l'IA locale ne reçoit que de petites tâches visuelles (un paragraphe à la fois).

État : **préparation** (contrats, configuration, squelette `app/vlm/`). Rien n'est encore branché à la boucle de l'application.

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
2. Chaque marque est rattachée aux lignes qu'elle touche (`interpret._touched`) → paragraphe(s) ; marque en marge → ¶ le
   plus proche verticalement. Une marque qui touche plusieurs ¶ éloignés (longue flèche) est notée pour `flag_arrow`.
3. Par paragraphe annoté : boîte = union des lignes du ¶ + marques rattachées + marges (défaut 28 pt, réglable) ;
   rendu 200 ppp ; **cadre fin** autour du ¶ cible (couleur de guide verte `ink.GUIDE`, jamais une couleur de stylo).
4. Écrit `manifest.json` + `slices/*.png`. Aucun appel IA.

### s02_infer
- Client Ollama en **HTTP direct** (`app/llm/ollama.py`, urllib, comme `llm/claude.py`) : `POST /api/chat`, image en
  base64, `format` = schéma JSON de `VlmAnswer` (ou `"json"`), `options = {temperature: 0, num_ctx}` ; `keep_alive` pour
  ne pas recharger le modèle entre tranches. Aucune dépendance `ollama` à ajouter.
- Message utilisateur = texte imprimé du ¶ + liste des marques (couleur, position) + consigne ; système = `prompts/system_vlm.txt`.
- Mesures : `total_duration`, `load_duration`, `eval_count` renvoyés par Ollama + chronomètre local.
- Réponse illisible : 1 nouvel essai, puis erreur enregistrée (la tranche compte comme échec dans le banc).
- Modèles : `config/models.json` (Qwen3-VL 8B, Qwen2.5-VL 7B, MiniCPM-V 8B ; Gemma 3 12B en option).

### s03_postprocess
1. Lexique (`config/lexicon.json`) appliqué au texte manuscrit (`text`) : remplacements exacts puis proches.
2. Ancres : `target` / `anchor` cherchés dans le texte du ¶ (`tracked.locate`, puis tolérance floue `difflib`, seuil
   `fuzzy_min`) ; le texte retenu est **celui du document**, pas celui du modèle.
3. Conflits : deux opérations qui se chevauchent dans le même ¶ → les deux en avertissement.
4. Écrit `clean_<modele>.json` et `plan_<modele>.json` (format `apply.py`).

### s04_benchmark
Par modèle, sur les tranches présentes dans `gold_standard.json` :
- suppressions : rappel / précision (appariement par recouvrement du texte visé) ;
- transcription : CER (distance de Levenshtein / longueur) sur `text` des remplacements, insertions, commentaires ;
- JSON valide (% de tranches) et ancrage (% d'opérations applicables sans « À vérifier ») ;
- secondes par tranche (moyenne, médiane) et durée de chargement.
Sortie : `benchmark_report.md` + `.csv`.

### s04_apply_docx
`plan_<modele>.json` → `apply.apply_plan` sur une **copie** du Word (`output/<document>_revise_<modele>.docx`) ;
auteur `reMarkable-AI (<modele>)`. Le Word de référence n'est jamais touché par le banc d'essai.

## 4. Décisions à prendre (avant d'écrire le code)

- **V-D1 Dépendances.** CLAUDE.md interdit d'en ajouter sans accord. Proposition : aucune (urllib pour Ollama,
  `difflib` au lieu de `rapidfuzz`, JSON au lieu de YAML pour `models`). Sinon : `rapidfuzz`, `PyYAML`, `PyMuPDF`.
- **V-D2 Matériel.** GPU / mémoire du PC Windows ? (8B en Q4 ≈ 6 Go de VRAM ; sinon CPU, très lent.)
- **V-D3 Intégration.** Après le banc : nouveau moteur `AI_ENGINE=ollama` dans la boucle (même `plan.json`), ou outil
  séparé seulement ?
- **V-D4 Langue des opérations.** Noms anglais (`delete`…) dans le contrat VLM, prompt en français (convention du projet).
- **V-D5 Dépôt.** Branche `vlm-local` du même dépôt ; fusion dans `main` seulement une fois un modèle retenu.

## 5. Jalons

- **V0** — contrats + configuration + squelette (fait) ; tests des contrats.
- **V1** — `s01_extract` sur un vrai retour (`data/versions/…/retour-*`) ; vérifier les tranches à l'œil.
- **V2** — `s02_infer` + `app/llm/ollama.py` (tests avec Ollama simulé, comme `test_claude_code.py`).
- **V3** — `s03_postprocess` + `s04_apply_docx` (réutilise `apply.py`).
- **V4** — `gold_standard.json` sur 2–3 pages + `s04_benchmark` ; premier rapport comparatif.
- **V5** — choix du modèle et du prompt ; décision V-D3.
