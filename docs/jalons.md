# Jalons — prompts à coller dans Claude Code

**État (2026-12-13) : application complète, écrite et testée dans le nuage sous Linux (18 tests, export PDF par LibreOffice,
traits de stylo simulés, Claude simulé). Reste J0 sur le PC Windows avec la vraie tablette, puis J1 (réglages).**

Mode d'emploi : une nouvelle session par jalon, lancée dans le dossier du dépôt (ex. `C:\ToDo\Revision-word-remarkable`). Coller le prompt tel quel.

---

## J0 — Vérification sur le PC (avec la vraie tablette)

```
Jalon J0 (voir CLAUDE.md, docs/architecture.md §4, §6, §11). Ne modifie pas le code avant d'avoir le rapport.
1. Installation : powershell -ExecutionPolicy Bypass -File .\installer.ps1 ; les tests passent-ils sous Windows ?
   (ceux qui demandent LibreOffice sont sautés s'il est absent : dis-le).
2. Export Word : python -c "from pathlib import Path; from app.pdf_ops import export; export.to_pdf(Path('documents/Essai.docx'), Path('scratch/essai.pdf'))"
   Durée ? Une instance Word que j'ai déjà ouverte reste-t-elle ouverte ?
3. Je lance l'agent, je jumelle la tablette, je dépose documents\Essai.docx (2–3 pages, un tableau) :
   la v1 arrive-t-elle dans le dossier « Révision » de la tablette ? Le code gris en bas de page est-il lisible et discret ?
4. Sur la tablette j'annote la v1 avec le code (rouge : barré, barré + mot, flèche d'insertion, ①+page ajoutée ;
   bleu : commentaire ; une marque noire) puis « Envoyer par courriel » vers mon adresse Outlook.
   - Nom de la pièce jointe reçue ? (doit contenir REV-xxxx vN)
   - Copie le PDF dans scratch\retour.pdf et vérifie : couche texte conservée (pagemap.page_text trouve « REV-… p1/… ») ?
     taille de page identique à sent.pdf ? couleurs réelles du rouge et du bleu (HSV) ? les traits sont-ils vectoriels ?
   - Lance ink.detect sur chaque page (script dans scratch\) : chaque marque trouvée, bonne couleur, pas de faux positifs ?
     Règle au besoin les seuils de ink.color_masks (et dis-moi lesquels).
4 bis. « Récupérer de la tablette » : j'annote la v1 (dont un trait rouge sur un mot précis, un trait sur le code gris en bas
   à droite de la page et une page ajoutée) puis je clique le bouton. Ouvre data\versions\<code>\v1\tablette-*.pdf :
   les traits tombent-ils exactement sur les mots ? Sinon, mesure le décalage et ajuste RM_WIDTH / RM_HEIGHT ou
   tablet_fetch.to_pdf_points (+ test). Couleurs reconnues (rouge, bleu) ? Page ajoutée à la bonne place ?
5. Power Automate (secours) : je crée le flux de docs/power_automate.md ; le PDF arrive-t-il dans INBOX_DIR ? délai ?
6. Claude Code installé et connecté (claude puis /login ; AI_ENGINE=auto sans clé) : durée d'une page ? part des limites
   du forfait consommée (/usage) ? Puis l'agent traite le retour ; ouvre le Word : modifications suivies correctes ? commentaires ?
   « À vérifier » justifiés ? Le Word s'ouvre-t-il sans réparation ? La v2 sur la tablette : surlignage jaune pâle visible
   sur l'écran couleur, commentaires absents ?
Rapport : tableau risque → résultat → décision. Mets à jour « État d'avancement » de CLAUDE.md.
```

## J1 — Réglages après les premiers vrais retours

```
Jalon J1 (voir CLAUDE.md, docs/architecture.md §5–§7). Je fournis 2 ou 3 vrais retours (data\versions\…\retour-*).
Pour chaque « À vérifier » ou erreur : cause (détection d'encre, regroupement des marques, lecture de Claude, localisation
du texte) → correction ciblée (seuils de ink.py, prompts.py, tracked.locate) + test qui reproduit le cas.
Ne jamais transformer un doute en correction devinée (D7). Mets à jour « État d'avancement ».
```

## Idées non faites

- Lire les traits vectoriels du PDF exporté au lieu de la différence d'images (si J0 montre qu'ils sont conservés).
- Insertion longue en vrais paragraphes Word (aujourd'hui : sauts de ligne dans le paragraphe).
- Marques sur les notes de bas de page et les en-têtes.
