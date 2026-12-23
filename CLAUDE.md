# Boucle de révision Word ↔ reMarkable — instructions pour Claude Code

Application locale Windows 11 : un Word déposé dans `DOCS_DIR` part en PDF sur la reMarkable Paper Pro ; l'utilisateur annote
au stylet (rouge = corrections, bleu = commentaires) et renvoie par courriel ; Power Automate dépose le PDF dans `INBOX_DIR` ;
l'agent détecte l'encre, Claude lit les marques, le script écrit dans le Word (suivi des modifications + commentaires) et
renvoie la version suivante, changements surlignés en bleu pâle, jusqu'à une version revenue sans marque.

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
- **Lecture des annotations** (choix « Lecture » de la fenêtre, `llm/switch.py`, gardé dans `data/engine.json`) : Claude ·
  Local (Ollama, `llm/ollama_vision.py`, rien ne sort du PC) · **Script + IA** (`script_read.py` : le code lit rayures, flèches,
  « // », entourés ; l'IA locale ne lit que l'écriture) · **Calque + Claude** (`layer_read.py` : Claude ne reçoit que le calque
  des notes, jamais le document, puis donne son avis sur les points douteux). Les deux derniers demandent les traits
  (`strokes.json`), donc un retour **récupéré de la tablette**. Moteur repris d'`agent-taches/app/revision/` (dépôt
  `Personal-projects`) : garder les deux copies alignées.
- « À vérifier » : chaque point propose des **choix tout prêts** (`apply.options_for`) et une **consigne** à l'IA ; « Appliquer »
  écrit tout en une seule nouvelle version (`loop.apply_corrections`, `corrections.json`). Les contradictions entre marques
  sont signalées (`apply.mark_conflicts`).
- **L'IA propose, le code applique** : réponse validée (pydantic, `llm/schemas.py`) ; le texte visé est retrouvé par le code
  (copie exacte, d'abord dans la ligne marquée, sinon occurrence unique du paragraphe). **Aucune correction devinée** :
  tout doute → commentaire « ⚠ À vérifier » (D7). Toute marque non expliquée par Claude → « À vérifier ».
- **Code de couleurs (§5)** : rouge **ou noir** = supprimer / remplacer (barré + mot) / insérer (flèche) / déplacer / renvoi (chiffre +
  page ajoutée) ; bleu = commentaire Word ; autre = à vérifier. À changer seulement avec `llm/prompts.py` et §5.
- **PDF renvoyé** : modifications du tour en bleu pâle (`CFE4FF`, choix de l'utilisateur repris d'agent-taches), « À vérifier » en orange pâle (`FFD9B3`), **aucun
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
- Git : dépôt `Revision-word-remarkable` (**public**), branche `main`. **Ne jamais committer `.env`, `data/`, `documents/`, `retours/`,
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
- `app/ink.py` détection de l'encre · `app/interpret.py` retour → `plan.json` · `app/apply.py` plan → Word · `app/llm/` Claude (`claude_code.py` forfait, `claude.py` API)
- `app/codes.py` codes REV · `app/remarkable.py` nuage reMarkable · `app/backups.py`
- `app/script_read.py` / `app/layer_read.py` lecture par le code (traits) · `app/llm/switch.py` choix du lecteur ·
  `app/llm/ollama_vision.py` + `app/llm/models_config.py` (`data/modeles.json`) · `app/lexicon.py` (`data/lexique.txt`)
- `app/bench.py` (`python -m app.bench <tour>`, banc d'essai des modèles) · `app/compare.py` (`python -m app.compare <tour>`)

## Conventions
- Identifiants et commentaires de code en anglais ; **UI, prompts et messages en français**.
- Horodatages ISO 8601 UTC ; date d'un tour = `AAAA-MM-JJTHH:MM:SSZ` (sert à reconnaître les changements à surligner).
- Coordonnées de page : points PDF, origine en haut à gauche (carte des pages et marques).
- Seuls les .docx de `DOCS_DIR` sont ouverts ; aucun chemin reçu par l'API.
- Serveur `127.0.0.1`, port aléatoire, jeton de session (`X-Token`, `?t=` ou cookie), vérification `Host`.

## Commandes
- Installer : `powershell -ExecutionPolicy Bypass -File .\installer.ps1`
- Lancer avec console (dépannage) : `.venv\Scripts\python -m app`
- Tests : `.venv\Scripts\python -m pytest -q` (113 tests ; ceux qui demandent LibreOffice sont sautés s'il est absent)

## État d'avancement
- [x] 2026-12-13 — application complète écrite dans le nuage (Linux) : boucle, moteur Word (suivi des modifications, commentaires,
  copie d'affichage surlignée), export + code + carte des pages, détection de l'encre, Claude (lecture des marques, pages ajoutées),
  verrou Word, interface, installation, recette Power Automate. 18 tests (LibreOffice, traits de stylo simulés en PDF, Claude simulé).
  `agent-taches` (dépôt `Personal-projects`) : courriel de la tablette avec pièce jointe `REV-xxxx vN` → tâche « Retour de révision » classée Terminé.
- [x] 2026-12-13 — moteur « Claude Code » (`AI_ENGINE`) : le forfait Pro remplace la clé API (5 tests, Claude Code simulé).
- [x] 2026-12-13 — « Récupérer de la tablette » (bouton) : traits lus dans le nuage, PDF reconstruit, même chaîne (3 tests, nuage simulé).
- [x] 2026-12-13 — 1er essai réel : récupération OK (marques trouvées) mais traits décalés → calibration par 4 croix ; `claude -p` non connecté.
- [x] 2026-12-23 — branche `moteur-agent-taches` : moteur de révision d'agent-taches repris (Script + IA, Calque + Claude, Local,
  choix « Lecture », choix tout prêts et consignes, conflits, lexique, archives, banc d'essai), surlignage bleu pâle. 113 tests.
- [ ] J0 sur le PC : export Word, envoi à la tablette, **format réel de l'export annoté** (couche texte, couleurs, taille), flux
  Power Automate, vraie lecture par Claude ; régler les seuils de `ink.py` sur un vrai retour.
