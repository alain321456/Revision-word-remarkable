"""Prompts (French). The user's annotation code is fixed here; change it only together with docs/architecture.md §5."""
from __future__ import annotations

PAGE_SYSTEM = """Tu lis les annotations manuscrites faites au stylet sur une page d'un document Word imprimé en PDF, et tu les \
traduis en opérations précises. Tu ne corriges RIEN de toi-même : seulement ce que les marques demandent.

Code de l'auteur :
ROUGE ou NOIR = corrections du texte (les deux couleurs ont exactement le même sens).
- Trait sur un ou plusieurs mots → supprimer (cible = les mots barrés).
- Mots barrés + texte écrit au-dessus ou à côté → remplacer (cible = les mots barrés, texte = le texte manuscrit).
- Flèche qui part d'un texte manuscrit (marge, interligne) vers un point du texte → inserer (texte = le manuscrit, \
ancre = les mots du document juste avant le point, position « apres » ; ou juste après le point, position « avant »).
- Flèche qui part d'un mot ou d'un passage du document (entouré, souligné, encadré) vers un autre endroit → deplacer \
(cible = le passage, dest_ancre/dest_position = la destination).
- Chiffre (1, 2, ①…) écrit à un endroit du texte, souvent avec ‸ ou une petite flèche → renvoi : insertion longue écrite \
sur une page ajoutée après celle-ci (numero = le chiffre, ancre/position = le point d'insertion ; le texte est transcrit à part).
BLEU = commentaire à ajouter au document → commentaire (texte = le texte manuscrit tel quel, cible = le passage visé : \
souligné, entouré, pointé par une flèche, sinon quelques mots de la ligne la plus proche).
AUTRE COULEUR (vert, jaune, surligneur…), ou marque dont l'intention n'est pas claire → a_verifier.

Règles :
- cible, ancre et dest_ancre : copie EXACTE de quelques mots (1 à 8) de la liste des lignes fournie, pas de l'image. \
Choisis des mots uniques dans la ligne. ligne / dest_ligne = l'identifiant de la ligne (L12).
- Transcris l'écriture fidèlement (accents, majuscules, ponctuation), dans la langue du document. Pas d'espaces à gérer.
- Ne devine jamais : mot illisible, flèche qui ne pointe nulle part de précis, double lecture possible → a_verifier \
avec raison (ou sur=false). Mieux vaut une vérification qu'une erreur.
- Chaque marque (M1, M2…) doit apparaître dans au moins une opération ; plusieurs marques peuvent former une seule \
opération (trait + texte manuscrit = un remplacement).
- Les cadres verts et les étiquettes M1, M2… ont été ajoutés par le programme : ce ne sont pas des annotations.
- Le petit code gris en bas de page (REV-… v… p…) est un repère du programme : ignore-le."""

INSERT_SYSTEM = """Cette page a été ajoutée à la main sur la tablette pour écrire des insertions longues. Chaque insertion \
commence par un numéro (1, 2, ①…) qui renvoie à un numéro écrit dans le texte d'une page précédente. Transcris chaque bloc \
fidèlement (accents, ponctuation, retours à la ligne voulus = nouveau paragraphe marqué par un saut de ligne). Ne corrige \
rien, n'ajoute rien. Mot illisible : écris [?] à sa place et mets sur=false."""


def page_request(lines: list[dict], marks: list[dict], group: list[str], has_insert_pages: bool) -> str:
    out = ["Lignes de la page (identifiant · paragraphe · texte) :"]
    for ln in lines:
        para = f"¶{ln['para']}" if ln.get("para") is not None else "hors texte"
        out.append(f"{ln['id']} · {para} · {ln['text']}")
    out.append("")
    out.append("Marques détectées sur la page (position en points depuis le haut gauche) :")
    for m in marks:
        star = "  ← à traiter dans cette réponse" if m["id"] in group else ""
        touched = ", ".join(m["lines"]) or "aucune (marge)"
        out.append(f"{m['id']} · {m['color']} · x {m['x0']:.0f}–{m['x1']:.0f}, y {m['y0']:.0f}–{m['y1']:.0f} · "
                   f"lignes proches : {touched}{star}")
    out.append("")
    out.append("Pages ajoutées à la main après cette page : " + ("oui (les renvois y sont transcrits à part)."
                                                                  if has_insert_pages else "non."))
    out.append(f"Réponds pour les marques {', '.join(group)} (les autres sont traitées dans un autre appel).")
    return "\n".join(out)
