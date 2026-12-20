# Boucle de révision Word ↔ reMarkable — variante VLM local — instructions pour Claude Code

> **Branche `vlm-local`** (2026-12-20) : préparation d'un pipeline de lecture des marques par **modèles vision
> locaux 7B–8B (Ollama)** et un **banc d'essai** comparatif. Plan, contrats et jalons V0–V5 : `docs/pipeline_vlm.md`.
> Code : `app/vlm/` (s01_extract → s04), `config/models.json`, `config/lexicon.json`, `prompts/system_vlm.txt`.
> Le banc travaille sur des **copies** (`work/`, `output/`, non versionnés) ; le Word de référence n'est jamais touché.
> Décisions (§4 du plan) : **aucune nouvelle dépendance**, modèles **7B–8B**, **intégré** : moteur `AI_ENGINE=ollama` (V6).

Application locale Windows 11 : un Word déposé dans `DOCS_DIR` part en PDF sur la reMarkable Paper Pro ; l'utilisateur annote
au stylet (rouge = corrections, bleu = commentaires) et renvoie par courriel ; Power Automate dépose le PDF dans `INBOX_DIR` ;
l'agent détecte l'encre, Claude lit les marques, le script écrit dans le Word (suivi des modifications + commentaires) et
renvoie la version suivante, changements surlignés en jaune pâle, jusqu'à une version revenue sans marque.

**Application complète (2026-12-13), installable avec `installer.ps1`. À faire sur le PC : J0 (`docs/jalons.md`).**
Détails : `docs/architecture.md` (lire la section utile, pas tout le fichier). Flux courriel : `docs/power_automate.md`.
Projets voisins à imiter (dépôt `Personal-projects`) : `agent-slides/` (lancement, Claude par HTTPS, Starlette), `agent-taches/` (reMarkable, Office par PowerShell).

## Contraintes non négociables
- **Aucune fenêtre de commande** à l'usage : `pythonw.exe`, logs dans `data/logs/app.log`, boîte de message si arrêt sur erreur.
- **Aucun accès à la boîte courriel** (ni Graph, ni OAuth, ni IMAP) : le retour passe par Power Automate → dossier OneDrive.
- **Le Word de référence est dans `DOCS_DIR`** ; le script y écrit directement, en **suivi des modifications** (auteur `AUTHOR`),
  après une copie horodatée dans `data/backups/`, par remplacement atomique, **jamais pendant qu'il est ouvert dans Word**
  (`~$…` ou verrou → `ATTENTE_WORD`) ni s'il a changé pendant le calcul (empreinte relue).
- **Moteur IA** (`AI_ENGINE`) : `claude-code` = forfait Pro de l'utilisateur par `claude -p` (`llm/claude_code.py` : images dans
  un dossier temporaire, outil Read seul, réponse JSON, jamais de clé transmise) ; `api` = clé + crédits (`llm/claude.py`) ;
  `auto` = clé si présente, sinon Claude Code. L'utilisateur préfère son forfait Pro (pas de clé payante).
  `ollama` (branche `vlm-local`) = modèle vision local (`app/vlm/engine.py` : s01 → s02 → s03, même `plan.json`,
  `OLLAMA_MODEL` / `OLLAMA_URL`) ; pages ajoutées transcrites par Claude s'il est là, sinon « À vérifier ».
- **L'IA propose, le code applique** : réponse validée (pydantic, `llm/schemas.py`) ; le texte visé est retrouvé par le code
  (copie exacte, d'abord dans la ligne marquée, sinon occurrence unique du paragraphe). **Aucune correction devinée** :
  tout doute → commentaire « ⚠ À vérifier » (D7). Toute marque non expliquée par Claude → « À vérifier ».
- **Code de couleurs (§5)** : rouge **ou noir** = supprimer / remplacer (barré + mot) / insérer (flèche) / déplacer / renvoi (chiffre +
  page ajoutée) ; bleu = commentaire Word ; autre = à vérifier. À changer seulement avec `llm/prompts.py` et §5.
- **PDF renvoyé** : modifications du tour en jaune pâle (`FFF3B0`), « À vérifier » en orange pâle (`FFD9B3`), **aucun
  commentaire** (choix de l'utilisateur). Le texte de la copie d'affichage = vue acceptée du Word (la carte des pages en dépend) :
  jamais de nouveau paragraphe créé par l'agent (sauts de ligne `w:br`).
- Envoi reMarkable : **racine de « Mon reMarkable » par défaut** (`REMARKABLE_FOLDER` vide, choix de l'utilisateur : la recherche
  d'un dossier lit chaque document de la tablette au premier envoi, trop long).
- **« Récupérer de la tablette » sur clic seulement** (`tablet_fetch.py`, rmscene) : jamais de récupération automatique ;
  une version déjà traitée n'est jamais réappliquée. Le courriel + Power Automate reste le chemin de secours.
- **Calibration** (`data/calibration.json`) : la grille par défaut (1404×1872) décale les traits sur la Paper Pro ; toujours
  calibrer (bouton) avant de juger la lecture des marques.
- Module reMarkable : `app/remarkable.py` = **copie identique** de `agent-taches/app/remarkable.py` du dépôt `Personal-projects` (API non officielle) ;
  jeton dans `data/remarkable.json`, jamais recopié ni affiché.
- L'IA ou la tablette absente, lente ou incohérente ne fait jamais planter la boucle : état `ERREUR` / `A_ENVOYER` + bouton.
- Git : dépôt `Revision-word-remarkable` (**public**) ; branche `main` = application, branche `vlm-local` = banc d'essai VLM (fusion dans `main` seulement après le choix d'un modèle). **Ne jamais committer `.env`, `data/`, `documents/`, `retours/`,
  `scratch/`.** Ne pas modifier `.env`. Ne jamais saisir de code de jumelage ni de mot de passe.
- JS : jamais `innerHTML` avec des données (texte du document, réponses de l'IA).

## Stack
Python 3.12 (venv) · Starlette + uvicorn (fil de fond) · navigateur par défaut, pywebview en option (`--window`) · SQLite WAL ·
HTML/JS/CSS vanilla (`web/`) · python-docx ≥ 1.2 + lxml · pypdfium2 (rendu, texte positionné) · pypdf (code en pied de page) ·
numpy + opencv-python-headless (encre) · rmscene (traits .rm) · Pillow · pydantic · httpx (reMarkable) · **Claude Code `claude -p`** (forfait) ou **Claude par HTTPS direct** (urllib, sans SDK) ·
pytest. Ne pas ajouter d'autre dépendance sans le demander.

## Carte du code
- `app/main.py` lancement (pythonw, instance unique, `--no-browser` à l'ouverture de session) · `app/api.py` routes · `app/config.py` `.env`
- `app/loop.py` **la boucle** (inscription, envoi d'une version, retour, analyse, application, fin) · `app/worker.py` fil unique
- `app/docx_ops/` `textmodel.py` vue acceptée + découpage des runs · `tracked.py` w:ins/w:del, commentaires, recherche · `display.py` copie d'affichage
- `app/pdf_ops/` `export.py` Word/LibreOffice · `stamp.py` code en pied de page · `pagemap.py` lignes ↔ paragraphes
- `app/ink.py` détection de l'encre · `app/interpret.py` retour → `plan.json` · `app/apply.py` plan → Word · `app/llm/` Claude (`claude_code.py` forfait, `claude.py` API) + `ollama.py` (modèles locaux)
- `app/vlm/` banc d'essai VLM local (contrats `contracts.py`, étapes s01–s04, `python -m app.vlm`)
- `app/codes.py` codes REV · `app/remarkable.py` nuage reMarkable · `app/backups.py`

## Conventions
- Identifiants et commentaires de code en anglais ; **UI, prompts et messages en français**.
- Horodatages ISO 8601 UTC ; date d'un tour = `AAAA-MM-JJTHH:MM:SSZ` (sert à reconnaître les changements à surligner).
- Coordonnées de page : points PDF, origine en haut à gauche (carte des pages et marques).
- Seuls les .docx de `DOCS_DIR` sont ouverts ; aucun chemin reçu par l'API.
- Serveur `127.0.0.1`, port aléatoire, jeton de session (`X-Token`, `?t=` ou cookie), vérification `Host`.

## Commandes
- Installer : `powershell -ExecutionPolicy Bypass -File .\installer.ps1`
- Lancer avec console (dépannage) : `.venv\Scripts\python -m app`
- Tests : `.venv\Scripts\python -m pytest -q` (ceux qui demandent LibreOffice sont sautés s'il est absent ; 2 tests de `test_remarkable.py` échouent déjà dans l'original : modules d'`agent-taches` absents)

## État d'avancement
- [x] 2026-12-13 — application complète écrite dans le nuage (Linux) : boucle, moteur Word (suivi des modifications, commentaires,
  copie d'affichage surlignée), export + code + carte des pages, détection de l'encre, Claude (lecture des marques, pages ajoutées),
  verrou Word, interface, installation, recette Power Automate. 18 tests (LibreOffice, traits de stylo simulés en PDF, Claude simulé).
  `agent-taches` (dépôt `Personal-projects`) : courriel de la tablette avec pièce jointe `REV-xxxx vN` → tâche « Retour de révision » classée Terminé.
- [x] 2026-12-13 — moteur « Claude Code » (`AI_ENGINE`) : le forfait Pro remplace la clé API (5 tests, Claude Code simulé).
- [x] 2026-12-13 — « Récupérer de la tablette » (bouton) : traits lus dans le nuage, PDF reconstruit, même chaîne (3 tests, nuage simulé).
- [x] 2026-12-13 — 1er essai réel : récupération OK (marques trouvées) mais traits décalés → calibration par 4 croix ; `claude -p` non connecté.
- [ ] J0 sur le PC : export Word, envoi à la tablette, **format réel de l'export annoté** (couche texte, couleurs, taille), flux
  Power Automate, vraie lecture par Claude ; régler les seuils de `ink.py` sur un vrai retour.
- [x] 2026-12-20 — branche `vlm-local` : plan `docs/pipeline_vlm.md`, contrats pydantic, configuration, prompt, squelette `app/vlm/` (V0, 6 tests).
- [x] 2026-12-20 — V1 `s01_extract` : une tranche par paragraphe annoté (cadre vert, marges), marques orphelines, pages ajoutées ; `python -m app.vlm extract` (4 tests).
- [x] 2026-12-20 — V2 `app/llm/ollama.py` (urllib, sans proxy) + `s02_infer` : demande par tranche, lecture tolérante, 1 nouvel essai, mesures (temps, jetons, mémoire) ; `python -m app.vlm infer` (11 tests).
- [x] 2026-12-20 — V3 `s03_postprocess` (lexique, ancres exactes/sous l'encre/floues, cohérence couleur, conflits, oublis → « À vérifier ») + `s04_apply_docx` (copie du Word par `apply.apply_plan`) ; `post`, `apply` (7 tests, chaîne complète).
- [x] 2026-12-20 — V4 `gold` (gold_standard.json pré-rempli depuis un modèle, jamais écrasé) + `bench` (F1, ratures, CER, signalements, JSON, ancrage, vitesse, mémoire ; rapport .md + .csv, écarts) (4 tests).
- [x] 2026-12-20 — V6 moteur `AI_ENGINE=ollama` dans la boucle (`app/vlm/engine.py`, `main.make_ollama_engine`) : même `plan.json`, images `pN-PK.png` servies, Ollama absent → ERREUR + « Relancer », retour sans encre → aucun appel (4 tests).
- [ ] Sur le PC : Ollama + 3 modèles, V1–V4 sur un vrai retour (gold de 2–3 pages), V5 choix du modèle (`OLLAMA_MODEL`) et du prompt.
