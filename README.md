# Révision Word ↔ reMarkable — variante VLM local

> Branche `vlm-local` : essai de modèles vision **locaux** (Ollama) à la place de Claude, et comparaison :
> voir `docs/pipeline_vlm.md`. L'application d'origine fonctionne ici à l'identique ; avec `AI_ENGINE=ollama` dans
> `.env` (Ollama installé, `ollama pull qwen3-vl:8b`), les annotations sont lues par le modèle local.

Réviser un document Word au stylet sur la reMarkable Paper Pro : vos annotations reviennent dans le Word, en suivi des
modifications, et la version suivante repart sur la tablette avec les changements surlignés.

## Installation (une fois)

0. `git clone https://github.com/alain321456/Revision-word-remarkable C:\ToDo\Revision-word-remarkable` puis `cd C:\ToDo\Revision-word-remarkable` (branche d'essai : `git checkout vlm-local`).
1. `powershell -ExecutionPolicy Bypass -File .\installer.ps1` (Python, dépendances, `.env`, raccourcis, tests).
2. Claude : par défaut, votre **forfait Claude (Pro ou Max) par Claude Code** — installez Claude Code, lancez `claude`
   une fois et faites `/login`. (Autre possibilité : une clé API dans `ANTHROPIC_API_KEY`, crédits prépayés.)
   Dans `.env`, mettez aussi `INBOX_DIR` (dossier OneDrive des retours).
3. Créer le flux Power Automate : `docs/power_automate.md`.
4. Lancer « Révision reMarkable » et jumeler la tablette (code à 8 caractères de my.remarkable.com).

L'agent démarre aussi à l'ouverture de session, sans fenêtre : la boucle tourne en arrière-plan.

## Utilisation

1. **Déposer** le fichier Word dans `documents\` (ou le dossier `DOCS_DIR`). La v1 arrive dans le dossier « Révision »
   de la tablette : `REV-a3f2 v1 - Titre`.
2. **Annoter** au stylet :

   | Couleur | Marque | Effet dans le Word |
   |---|---|---|
   | Rouge ou noir | trait sur un mot | suppression |
   | Rouge ou noir | mot barré + mot écrit au-dessus | remplacement |
   | Rouge ou noir | flèche d'un texte écrit vers un point du texte | insertion |
   | Rouge ou noir | flèche d'un passage du texte vers un autre endroit | déplacement |
   | Rouge ou noir | chiffre ① dans le texte + page ajoutée après la page avec « ① texte… » | insertion longue |
   | Bleu | texte écrit | commentaire Word |
   | Autre | — | « ⚠ À vérifier » |

3. **Renvoyer** : dans la fenêtre de l'agent, bouton **« Récupérer de la tablette »** du document.
   (Autre possibilité : Partager › Envoyer par courriel → votre adresse Outlook, avec le flux Power Automate.)
4. L'agent écrit les corrections dans le Word (suivi des modifications ; vos commentaires bleus en commentaires Word) et
   envoie la **v2** : changements en **jaune pâle**, points à vérifier en **orange pâle**, sans les commentaires.
5. On recommence. Une version renvoyée **sans aucune annotation** termine la révision.

Si le Word est ouvert quand le retour arrive, l'agent attend que vous le fermiez (« Fermez le Word »).
Une marque douteuse n'est jamais devinée : elle devient un commentaire « ⚠ À vérifier » dans le Word, avec l'image de la
marque dans la fenêtre de l'agent (« Détails »).

## Fenêtre de l'agent

Documents en révision, version, état, derniers retours (modifications, commentaires, à vérifier), boutons « Ouvrir le Word »,
« Renvoyer » (nouvelle version après des retouches à l'ordinateur), « Terminer ».
