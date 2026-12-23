# Architecture — boucle de révision Word ↔ reMarkable Paper Pro

Lire seulement la section utile. Décisions validées : §12.

## 1. But

Réviser un document Word **au stylet** sur la reMarkable Paper Pro, sans jamais retaper les corrections :

1. un fichier Word déposé dans `DOCS_DIR` part sur la tablette en PDF (v1), dans le dossier « Révision » ;
2. l'utilisateur annote au stylet (code de couleurs, §5), puis « Envoyer par courriel » depuis la tablette ;
3. un flux Power Automate dépose le PDF annoté dans `INBOX_DIR` (dossier OneDrive synchronisé) ;
4. l'agent détecte l'encre, Claude lit les marques, le script écrit les corrections **dans le Word de référence**
   (suivi des modifications, commentaires) ;
5. la v2 repart sur la tablette, **changements surlignés en bleu pâle**, « À vérifier » en orange pâle, sans les commentaires ;
6. la boucle s'arrête quand une version revient **sans aucune marque** (ou bouton « Terminer »).

```
Word (DOCS_DIR) ─▶ copie d'affichage ─▶ PDF ─▶ code en pied de page ─▶ carte des pages ─▶ nuage reMarkable « Révision »
      ▲                                                                                        │ annotations
      │ suivi des modifs + commentaires                                                         ▼
  apply.py ◀── plan.json ◀── interpret.py (encre + Claude) ◀── INBOX_DIR ◀── Power Automate ◀── courriel de la tablette
```

## 2. Dossiers et fichiers

| Où | Quoi |
|---|---|
| `DOCS_DIR` (défaut `documents\`) | les .docx de référence ; l'utilisateur les ouvre et les modifie dans Word ; l'agent y écrit |
| `INBOX_DIR` (défaut `retours\`) | PDF annotés déposés par Power Automate → `traites\` ; un PDF sans code REV n'est pas touché |
| `data\app.db` | registre SQLite (§3) |
| `data\versions\<code>\v<n>\` | `display.docx` (copie d'affichage), `paras.json` (texte de ses paragraphes), `raw.pdf`, `sent.pdf` (avec le code), `pagemap.json` |
| `…\v<n>\retour-<id>\` | `returned.pdf`, images des marques (`p3-M2.png`, `p3-page.png`, `ajout-4.png`), `plan.json`, `result.docx`, `result.json` |
| `data\backups\<nom>\` | copie horodatée du Word avant chaque écriture (`BACKUP_KEEP`) |
| `data\remarkable.json` | jeton de la tablette (jamais versionné, jamais recopié) |

## 3. Registre (`app/schema.sql`)

- `documents` : `code` (4 caractères, alphabet sans 0/o/1/l/i) ↔ `docx_name` ↔ `version` courante ↔ `status`
  (`ENVOYE`, `A_ENVOYER`, `TRAITEMENT`, `ATTENTE_WORD`, `TERMINE`, `ERREUR`) + message affiché.
- `versions` : une ligne par PDF produit ; `round_date` = date des modifications surlignées dans cette version.
- `rounds` : un retour annoté (empreinte SHA-256 unique : un même PDF n'est jamais traité deux fois), compteurs
  appliqué / commentaires / à vérifier.

## 4. Envoi d'une version (`loop.send_version`)

1. **Copie d'affichage** (`docx_ops/display.py`) du Word de référence : toutes les modifications suivies acceptées,
   celles **du dernier tour** (auteur `AUTHOR` + date du tour) ombrées `CFE4FF` (bleu pâle) ; une suppression du tour ombre le caractère
   qui suit ; texte sous un commentaire « ⚠ À vérifier » (auteur `Agent révision`) ombré `FFD9B3` ; **tous les commentaires
   retirés**. Les marques de paragraphe insérées/supprimées sont neutralisées : la liste des paragraphes reste celle de la
   « vue acceptée » du Word (§7).
2. **PDF** par Word (PowerShell/COM, copie du fichier, `CREATE_NO_WINDOW`, instance déjà ouverte jamais fermée) ;
   LibreOffice en repli (`PDF_ENGINE`).
3. **Code** gris 7 pt en bas à gauche de chaque page : `REV-a3f2 v2 p3/12` (`pdf_ops/stamp.py`).
4. **Carte des pages** (`pdf_ops/pagemap.py`) : lignes du PDF (pypdfium2, boîtes en points, origine en haut à gauche)
   alignées mot à mot (difflib, fenêtre glissante page par page) avec le texte des paragraphes de la copie d'affichage →
   pour chaque ligne : `para`, `start`, `end` (étendue de caractères dans le paragraphe).
5. **Envoi** : `REV-a3f2 v2 - Titre.pdf` à la **racine** de « Mon reMarkable » (`REMARKABLE_FOLDER` vide, défaut : un seul
   document publié) ou dans le dossier `REMARKABLE_FOLDER` (le premier envoi lit alors chaque document de la tablette) (API sync non officielle, `app/remarkable.py`,
   copie de `agent-taches`, dépôt `Personal-projects`) ; repli à la racine si le format du nuage est illisible. Tablette injoignable → `A_ENVOYER`,
   nouvel essai toutes les 2 minutes et bouton « Réessayer l'envoi ». Une version n'est jamais perdue.

## 5. Code d'annotation (fixé par l'utilisateur, `llm/prompts.py`)

| Marque | Opération |
|---|---|
| **Rouge ou noir** (même sens) — trait sur un ou plusieurs mots | `supprimer` |
| **Rouge ou noir** — mots barrés + texte écrit au-dessus / à côté | `remplacer` |
| **Rouge ou noir** — flèche partant d'un texte manuscrit vers un point du texte | `inserer` |
| **Rouge ou noir** — flèche partant d'un mot/passage du document vers un autre endroit | `deplacer` |
| **Rouge ou noir** — chiffre (1, 2, ①…) dans le texte + page ajoutée après la page, où le même chiffre précède le texte | `renvoi` (insertion longue) |
| **Bleu** — texte manuscrit | `commentaire` Word (auteur `COMMENT_AUTHOR`), ancré sur le passage visé |
| Autre couleur, marque ambiguë, illisible | `a_verifier` |

Les commentaires bleus sont dans le Word mais **jamais** dans le PDF renvoyé (choix de l'utilisateur).

## 6. Retour (`loop.process_return` → `interpret.analyze`)

1. **Fichier stable** (taille identique sur deux passages) → empreinte → identification par le nom (`REV-xxxx vN`) ou, à
   défaut, par le code en pied de page. Sans code → **laissé en place** (le dossier peut servir à un autre outil).
2. **Appariement des pages** : le code `pK` de chaque page ; une page sans code = page ajoutée sur la tablette (renvois).
   Si l'export n'a plus de couche texte : appariement par ressemblance d'image, dans l'ordre.
3. **Encre** (`ink.py`) : rendu 150 ppp de la page envoyée et de la page annotée, recalage (corrélation de phase),
   différence, couleur en HSV (rouge / bleu / autre), traits proches regroupés en **marques** M1, M2… (boîtes en points).
4. **Claude** — moteur au choix (`AI_ENGINE`) : **Claude Code** `claude -p` avec le forfait de l'utilisateur
   (`llm/claude_code.py` : images écrites dans un dossier temporaire, seul l'outil Read permis, réponse = un objet JSON
   validé, un nouvel essai si invalide, limites du forfait signalées en clair) ou **API** (`llm/claude.py`, HTTPS direct,
   outil à schéma pydantic, clé + crédits). Même demande dans les deux cas : page annotée avec cadres verts et étiquettes,
   agrandissements des marques, **liste des lignes** (id, ¶, texte) et des marques (couleur, lignes proches) → opérations
   (`llm/schemas.py`). `cible` / `ancre` = copie exacte de mots de la liste des lignes, jamais une position. 10 marques
   par appel au plus. Pages ajoutées : transcription des blocs numérotés. Page blanche ignorée.
5. Toute marque que Claude n'explique pas devient `a_verifier`. Le plan est écrit dans `plan.json` : si le Word est
   ouvert, on n'interroge pas Claude une deuxième fois.
6. Aucune marque et aucune page ajoutée → `SANS_ANNOTATION`, document `TERMINE`, rien n'est renvoyé.

## 6 bis. « Récupérer de la tablette » (`tablet_fetch.py`, sur clic seulement)

Autre chemin de retour, sans courriel : bouton **« Récupérer de la tablette »** d'un document (jamais automatique).
1. Version courante seulement ; refus si elle a déjà été traitée (annoter la suivante) ou si elle n'est pas sur la tablette.
2. Id du document dans le nuage gardé à l'envoi (`versions.rm_id`) ; à défaut, recherche par nom (lente, une fois).
3. Lecture du nuage : `.content` (ordre des pages, pages ajoutées, pages supprimées), un `.rm` par page annotée,
   traits lus avec **rmscene** (couleur du stylo : rouge/bleu/autre ; surligneur = autre).
4. Reconstruction du PDF que la tablette aurait exporté : pages de `sent.pdf` (couche texte et code REV gardés) + traits en
   vecteurs ; pages ajoutées = pages blanches avec leurs traits. Coordonnées : grille reMarkable `RM_WIDTH`×`RM_HEIGHT`
   (1404×1872 à 226 ppp, x depuis le centre), page ajustée à l'écran, alignée en haut, centrée — **remplacé par la
   calibration** dès qu'elle existe : document « Calibration révision » (Letter + A4, 4 croix), un rond sur chaque croix,
   « Lire la calibration » ajuste x → a·x + b et y → c·y + d par taille de page (`data/calibration.json`, écart < 12 pt).
   Premier essai réel (Paper Pro) : traits décalés sans calibration.
5. Aucun trait → message « Aucune annotation pour l'instant », aucun tour créé. Sinon : `process_return` (même chaîne que
   le courriel), empreinte = traits lus (un même état de la tablette n'est jamais traité deux fois).

## 6 ter. Lecteurs des annotations (repris d'`agent-taches/app/revision/`)

Le choix « Lecture » en haut de la fenêtre (`llm/switch.py`, `data/engine.json`) désigne qui lit un retour :

| Choix | Qui lit quoi | Sort du PC |
|---|---|---|
| Claude | Claude lit les pages annotées (`interpret.py`) | pages, à Claude |
| Local (Ollama) | modèle de vision d'Ollama (`llm/ollama_vision.py`, `OLLAMA_MODEL`) | rien |
| Script + IA | le code lit rayures, flèches, « // », entourés (`script_read.py`) ; l'IA locale ne lit que l'écriture, dessinée seule | rien |
| Calque + Claude | même lecture par le code ; Claude reçoit le calque des notes seul, le transcrit avec les flèches mesurées, puis donne son avis sur les points douteux (`layer_read.py`) | calque des notes seulement |

Script + IA et Calque + Claude demandent les traits de la tablette (`strokes.json`, sauvés par « Récupérer de la tablette »).
Après la lecture, `data/lexique.txt` (un terme par ligne, `UPE => UPF` pour une correction) corrige l'écriture lue (`lexicon.py`),
et `data/modeles.json` règle chaque modèle Ollama (options, `keep_alive`, seuil approché). Mesures et comparaison :
`python -m app.bench <tour>` (exactitude, temps, mémoire vidéo par modèle, vérité terrain `gold.json`) et `python -m app.compare <tour>`.

« Détails » d'un retour : les points « À vérifier » d'abord, chacun avec ses **choix tout prêts** (tel que lu, l'autre lecture,
l'autre endroit…, « Ignorer ») et une **consigne** pour l'IA ; « Appliquer » écrit tout en une seule nouvelle version
(`loop.apply_corrections`). Les points tranchés par l'avis de Claude restent visibles. « Archiver » range un document
(`documents.archived_at`) sans changer son état ; les documents fermés par l'ancien « Terminer » passent aux Archives.

## 7. Application au Word (`apply.py`, `docx_ops/`)

- **Vue acceptée** (`textmodel.py`) : paragraphes du corps dans l'ordre (tableaux compris, zones de texte exclues) ;
  texte = runs visibles (hors `w:del`/`w:moveFrom`). Toutes les positions sont des positions dans ce texte.
- **Alignement** des paragraphes envoyés (`paras.json`) avec ceux du Word actuel (difflib) : identiques → l'étendue de
  la ligne reste valable ; modifiés (ratio > 0,85) → recherche dans tout le paragraphe ; disparus → `a_verifier`.
  L'utilisateur peut donc accepter/refuser des modifications ou écrire dans le Word entre deux tours.
- **Localisation** (`tracked.locate`) : texte normalisé (casse, apostrophes, guillemets, espaces), d'abord dans l'étendue
  de la ligne marquée, sinon occurrence unique dans le paragraphe ; sinon → `a_verifier`. **Rien n'est deviné.**
- **Écriture** : `w:del` / `w:ins` (auteur `AUTHOR`, date du tour), mise en forme reprise du texte voisin ou remplacé ;
  espaces gérés (suppression d'un mot entier = une espace en moins ; insertion entre deux mots = espaces ajoutées) ;
  déplacement = suppression + insertion ; texte multi-lignes = sauts de ligne (`w:br`), jamais de nouveau paragraphe
  (la liste des paragraphes reste stable). Opérations appliquées **du bas vers le haut** de la page.
- **« ⚠ À vérifier »** : commentaire Word (auteur `Agent révision`) au meilleur endroit encore trouvable, avec la raison,
  ce qui a été lu et le nom de l'image de la marque (`data\versions\…\retour-<id>\`).
- **Verrou Word** : fichier `~$…` présent ou ouverture en écriture refusée → `ATTENTE_WORD`, nouvel essai à chaque passage
  (bouton « Relancer »). Empreinte du Word relue après le calcul : modifié entre-temps → on recommence plus tard.
- Écriture = copie horodatée dans `data\backups\`, puis `result.docx` copié à côté et remplacement atomique.

## 8. Fin de boucle

Version revenue sans marque → `TERMINE`. Bouton « Terminer » → `TERMINE` (un retour ultérieur est quand même traité).
« Renvoyer » → nouvelle version à partir du Word tel qu'il est (après des retouches à l'ordinateur), sans surlignage.

## 9. Interface et lancement

Starlette + uvicorn sur `127.0.0.1`, port libre, jeton de session (`X-Token`, `?t=`, cookie), vérification `Host`.
Page unique (`web/`) : jumelage de la tablette, documents (état, version, derniers tours), « Détails » d'un tour (opérations,
raisons, image de chaque marque à vérifier), « Ouvrir le Word », « Renvoyer », « Réessayer l'envoi », « Terminer ».
Lancement sans console (`pythonw`) ; raccourci d'ouverture de session avec `--no-browser` : la boucle tourne en arrière-plan,
le raccourci du bureau rouvre la page de l'instance déjà lancée. `IDLE_QUIT_MINUTES=0` par défaut.

## 10. Passerelles et sécurité

- **Aucun accès à la boîte courriel** : Power Automate (côté Microsoft) dépose le PDF dans OneDrive ; l'agent ne lit qu'un dossier.
- L'API ne reçoit jamais de chemin : documents désignés par leur code, images par un nom strict (`p3-M2.png`).
- Claude ne fait que proposer (schéma validé) ; aucun code renvoyé n'est exécuté.
- Courriels de la tablette dans `agent-taches` (dépôt `Personal-projects`) : une pièce jointe `REV-xxxx vN` → tâche classée « Terminé »
  (« Retour de révision »), jamais Q1.

## 11. Limites connues et pistes

- Format exact de l'export reMarkable à vérifier en J0 (couche texte conservée ? couleurs ? recadrage ?). Les seuils de
  `ink.py` (différence 50, saturation 80/70) se règlent sur un vrai export.
- Surligneur jaune de la tablette = « autre » → À vérifier (le code de l'utilisateur n'en prévoit pas).
- Notes de bas de page, en-têtes, zones de texte : non corrigés (marques sur ces zones → À vérifier).
- Insertion longue sur plusieurs paragraphes : sauts de ligne dans un paragraphe (à convertir à la main si besoin).
- Piste : lire directement les traits vectoriels du PDF exporté (couleur exacte, pas de seuil) si l'export les conserve.

## 12. Décisions

- D1 : transport retour = **courriel de la tablette → Power Automate → dossier OneDrive** (pas de connexion à la boîte).
- D2 : identification = **nom du fichier** `REV-xxxx vN - Titre.pdf` + **code en pied de page** de chaque page.
- D3 : envoi = API sync reMarkable non officielle, module partagé avec `agent-taches` du dépôt `Personal-projects` (copie identique).
- D4 : code de couleurs du §5 (rouge ou noir = corrections, bleu = commentaires) ; barré + mot au-dessus = remplacement.
- D5 : commentaires bleus **absents** du PDF renvoyé ; changements du tour en bleu pâle (`CFE4FF`), « À vérifier » en orange pâle.
- D6 : Word de référence modifié **directement**, en suivi des modifications, après sauvegarde ; jamais pendant qu'il est ouvert.
- D7 : en cas de doute, **commentaire « ⚠ À vérifier »**, jamais de correction devinée.
- D8 : fin de boucle = version revenue sans marque.
- D10 : retour possible **depuis la tablette sur clic** (« Récupérer de la tablette »), le courriel reste en secours.
- D11 : moteur de lecture d'`agent-taches` repris tel quel (2026-12-23) ; changements du tour en bleu pâle.
- D9 : moteur IA par défaut = **forfait Claude Pro par Claude Code** (`claude -p`), clé API en option (`AI_ENGINE`).
