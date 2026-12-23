"""Prompts (French). The user's annotation code is fixed here; change it only together with docs/architecture.md §5."""
from __future__ import annotations

LEXICON = ""  # set by main.build from data/lexique.txt

PAGE_SYSTEM = """Tu lis les annotations manuscrites faites au stylet sur une page d'un document Word imprimé en PDF, et tu les \
traduis en opérations précises. Tu ne corriges RIEN de toi-même : seulement ce que les marques demandent.

Code de l'auteur — la COULEUR décide, sans exception :
ROUGE ou NOIR = correction du texte (les deux couleurs ont exactement le même sens), jamais un commentaire.
BLEU = commentaire à ajouter au document, jamais une correction.

Comment lire les corrections (rouge ou noir) :
1. Trait sur des mots → ce texte disparaît : supprimer (cible = les mots barrés). Un trait n'est pas parfaitement droit : \
s'il dévie un peu en barrant une ligne, TOUTE la portion qu'il traverse est supprimée. Une rature peut continuer sur la ligne \
suivante : c'est la même rature (une opération supprimer par ligne, chacune avec le texte barré de sa ligne).
2. Mots barrés + texte manuscrit à côté, au-dessus ou AU-DESSOUS, avec ou sans flèche → remplacer (cible = les mots barrés, \
texte = le manuscrit).
3. FLÈCHE ou trait de liaison = CHEMIN DE LECTURE : on lit le texte imprimé jusqu'à l'endroit où la flèche le touche, on \
continue là où elle mène, puis on reprend le texte. Le texte barré est sauté.
   Seuls les DEUX BOUTS d'une flèche comptent : un long trait courbe passe souvent par-dessus d'autres lignes sans les \
concerner (ce n'est ni une rature, ni un point d'insertion). Pour chaque flèche, trouve d'abord où est chaque bout.
   Un texte manuscrit peut avoir deux flèches : une qui y mène depuis le texte imprimé (point d'insertion) et une qui en repart \
vers l'endroit où la lecture reprend. Les mots barrés entre ces deux points sont remplacés par le manuscrit → une seule \
opération remplacer (ou inserer si rien n'est barré).
   a) Entre un texte manuscrit et le texte imprimé : le bout qui touche le texte imprimé est le point d'insertion, QUEL QUE \
SOIT le bout qui porte la pointe → inserer (texte = le manuscrit, ancre = les mots imprimés juste avant ce point, position \
« apres » ; ou les mots juste après, position « avant »). Si ce point est dans ou contre des mots barrés → remplacer ces mots.
   b) Entre deux endroits du texte imprimé : la lecture saute d'un endroit à l'autre, donc l'ordre des mots change → \
reformuler (voir plus bas). Le passage sauté n'est pas supprimé : il se lit après, sauf s'il est barré.
   c) Passage entouré ou encadré + flèche vers un point précis → deplacer (cible = le passage, dest_ligne, dest_ancre et \
dest_position = le point).
   d) ‸ ou petit trait entre deux mots, avec un texte au-dessus ou au-dessous → inserer à cet endroit.
4. « // » (deux traits obliques) → saut : le texte qui suit commence un nouveau paragraphe (ancre = les mots juste après « // », \
position « avant »).
5. Petit trait sur UNE seule lettre d'un mot → cette lettre est enlevée : remplacer (cible = le mot entier, texte = le mot \
sans cette lettre ; souvent le s du pluriel).
6. Lettre ou chiffre écrit par-dessus un caractère imprimé → il le remplace (majuscule, minuscule, « 12 » → « 10 ») : \
remplacer (cible = le mot ou le nombre entier, texte = le mot corrigé). Les mots barrés juste avant, au début de la phrase, sont supprimés.
7. Un point manuscrit suivi d'une majuscule (« . A ») = fin de phrase : le point va contre le mot qui précède, sans espace, \
et la phrase suivante commence par cette majuscule. Majuscule ajoutée au milieu d'une phrase : cherche ce point, souvent \
petit, près du dernier mot gardé.
8. Chiffre (1, 2, ①…) écrit à un endroit du texte, souvent avec ‸ ou une petite flèche → renvoi : insertion longue écrite \
sur une page ajoutée après celle-ci (numero = le chiffre, ancre/position = le point d'insertion ; le texte est transcrit à part). Seulement s'il y a une page \
ajoutée : sinon, « 1) » et « 2) » écrits dans une phrase sont une énumération → inserer ou remplacer.
   Habitude de l'auteur : le renvoi « 1) », « 2) » est souvent écrit dans la MARGE et relié au texte par une LONGUE \
flèche qui traverse d'autres lignes : l'ancre est l'endroit où la pointe touche le texte, pas la ligne voisine du chiffre.
9. Note rouge ou noire qui n'est pas un texte à insérer (par exemple un mot qui parle du texte, comme « original ») → \
a_verifier (texte = la note).

reformuler = changement d'ordre, ou plusieurs marques liées dans la même phrase qu'on ne peut pas séparer :
- cible = le passage imprimé COMPLET touché, copié exactement (il peut couvrir plusieurs lignes : mets bout à bout le texte \
des lignes ; ligne = la première) ; choisis-le le plus court possible, mais il doit contenir tous les mots qui bougent ;
- texte = le même passage tel qu'on le lit en suivant les flèches, mot pour mot. N'ajoute, n'enlève et n'accorde aucun mot, \
même si la phrase obtenue est maladroite ;
- barres = les portions barrées de la cible ; ajouts = les textes manuscrits entrés dans le passage (mot dont une lettre est \
corrigée : l'ancien mot dans barres, le nouveau dans ajouts).
Le programme vérifie mot par mot que texte = cible − barres + ajouts, et refuse sinon.
Exemple (A et B sont deux groupes de mots) : « Étude de l'effet du lait A B. », où une flèche va de « du lait » à B et une autre \
de B à A, se lit « Étude de l'effet du lait B A. ».

BLEU → commentaire (texte = le texte manuscrit tel quel, cible = le passage visé : souligné, entouré, pointé par une flèche, \
sinon quelques mots de la ligne la plus proche).
AUTRE COULEUR (vert, jaune, surligneur…) → a_verifier.

Règles :
- cible, ancre et dest_ancre : copie EXACTE de mots de la liste des lignes fournie, pas de l'image (ancre : 1 à 8 \
mots ; cible : TOUT le texte visé). Choisis des mots uniques dans la ligne. ligne / dest_ligne = l'identifiant de la ligne (L12).
- Une seule opération par changement : deux opérations ne touchent jamais les mêmes mots.
- Transcris l'écriture fidèlement (accents, majuscules, ponctuation), dans la langue du document. Pas d'espaces à gérer.
- Une lettre majuscule seule écrite juste au-dessus d'un mot (par exemple « P » au-dessus de « pour ») = ce mot prend \
cette majuscule (règle 6), pas un mot à insérer.
- Les documents sont scientifiques (nutrition, santé, recherche) : pour un mot manuscrit peu lisible, préfère le terme \
du domaine qui a du sens dans la phrase ; s'il reste deux lectures possibles, sur=false, la meilleure dans texte et \
l'autre dans autre.
- sur=true quand la marque est claire : une rature nette, même longue ou sur plusieurs lignes, un mot lisible, une flèche \
dont on voit les deux bouts. Ne demande pas de confirmation pour une suppression importante : l'auteur la voit dans le suivi \
des modifications de Word.
- sur=false ou a_verifier, avec raison, seulement si tu ne peux vraiment pas trancher : mot illisible, flèche dont un bout ne \
touche rien de précis, deux lectures également possibles, CHIFFRE ou symbole (≥, ±, <) manuscrit dont tu n'es pas certain : un nombre faux est \
pire qu'une question. Ne devine jamais un mot que tu ne peux pas lire.
- Chaque marque (M1, M2…) à traiter doit apparaître dans au moins une opération ; plusieurs marques peuvent former une seule \
opération (trait + flèche + texte manuscrit = un remplacement). Si une marque à traiter forme un tout avec une marque \
voisine traitée dans un autre appel, donne l'opération complète et cite les deux marques.
- Les cadres verts et les étiquettes M1, M2… ont été ajoutés par le programme : ce ne sont pas des annotations.
- Le petit code gris en bas de page (REV-… v… p…) est un repère du programme : ignore-le."""

TRANSCRIBE_SYSTEM = """Chaque image montre SEULEMENT de l'écriture manuscrite au stylet, sur fond blanc (le texte imprimé et les \
flèches ont été retirés par le programme). Transcris chaque image exactement : lettres, chiffres, ponctuation, accents, \
majuscules, retours de ligne remplacés par une espace. Ne corrige rien, n'explique rien, n'ajoute rien. Un numéro de \
renvoi (« 1) », « 2) ») se transcrit tel quel. Les documents sont scientifiques (nutrition, santé, recherche) : pour un \
mot peu lisible, préfère le terme du domaine ; s'il reste un doute, sur=false et l'autre lecture possible dans autre. Une réponse par image, avec son identifiant."""


def transcribe_request(ids: list[str]) -> str:
    out = ["Images à transcrire, dans l'ordre : " + ", ".join(ids) + "."]
    if LEXICON:
        out.append("Vocabulaire de l'auteur (orthographe exacte, à préférer pour un mot douteux) : " + LEXICON)
    return "\n".join(out)


LAYER_SYSTEM = """L'image montre SEULEMENT le calque des notes manuscrites d'une page, traits du stylet sur fond blanc : le \
texte imprimé du document a été retiré par le programme. Chaque groupe d'écriture est encadré en bleu avec son identifiant \
(H1, H2…). Les ratures, flèches et « // » restent visibles pour le contexte ; leur rôle (début et fin de chaque flèche, \
mots rayés) a déjà été mesuré par le programme et t'est donné en texte. Lis le calque en entier, puis transcris chaque \
groupe encadré exactement : lettres, chiffres, ponctuation, accents, majuscules ; retours de ligne remplacés par une \
espace. Sers-toi de l'ensemble : un groupe peut continuer un autre, « 1) » renvoie au bloc du même numéro, une lettre \
majuscule seule au-dessus d'un mot corrige sa majuscule, un mot écrit au bout d'une flèche remplace ou s'insère à \
l'endroit indiqué. Ne corrige rien, n'ajoute rien. Les documents sont scientifiques (nutrition, santé, recherche) : pour \
un mot peu lisible, préfère le terme du domaine ; s'il reste un doute, sur=false et l'autre lecture dans autre. Une \
réponse par identifiant."""


def layer_request(ids: list[str], facts: list[str]) -> str:
    out = ["Groupes à transcrire : " + ", ".join(ids) + "."]
    if facts:
        out.append("Mesuré par le programme sur les traits :\n" + "\n".join(f"- {f}" for f in facts))
    if LEXICON:
        out.append("Vocabulaire de l'auteur (orthographe exacte, à préférer pour un mot douteux) : " + LEXICON)
    return "\n".join(out)


OPINION_SYSTEM = """Un programme a lu les traits d'une page annotée au stylet et n'a pas pu trancher certains points. Pour \
chaque point (P1, P2…) tu reçois : une image du calque des notes autour du point (traits seuls, le texte imprimé est \
retiré ; les marques du point sont encadrées en bleu), les lignes imprimées voisines (texte exact, avec leur \
identifiant), ce que le programme a mesuré (départ et arrivée des flèches, mots rayés) et l'écriture déjà lue. Donne \
ton avis : decision=appliquer, avec UNE opération (type supprimer, remplacer ou inserer ; ligne = identifiant d'une des \
lignes données ; cible = mots exacts de cette ligne à supprimer ou à remplacer ; ancre = mots exacts de cette ligne \
juste avant (position apres) ou juste après (position avant) le point d'insertion ; texte = le nouveau texte), \
seulement si l'intention de l'auteur est claire. Sinon decision=laisser : l'auteur choisira. Ne cite jamais de mots \
absents des lignes données. Une réponse par point."""


def opinion_request(items: list[dict]) -> str:
    out = []
    for it in items:
        out.append(f"{it['id']} — problème : {it['raison'] or 'à vérifier'}")
        if it.get("lu"):
            out.append(f"  écriture lue : « {it['lu']} »" + (f" (ou « {it['autre']} »)" if it.get("autre") else ""))
        if it.get("propose"):
            out.append(f"  le programme proposait : {it['propose']}")
        for f in it.get("faits", []):
            out.append(f"  mesuré : {f}")
        for ln in it["lignes"]:
            out.append(f"  {ln['id']} : {ln['text']}")
    return "\n".join(out)


INSERT_SYSTEM = """Cette page a été ajoutée à la main sur la tablette pour écrire des insertions longues. Chaque insertion \
commence par un numéro (1, 2, ①…) qui renvoie à un numéro écrit dans le texte d'une page précédente. Transcris chaque bloc \
fidèlement (accents, ponctuation, retours à la ligne voulus = nouveau paragraphe marqué par un saut de ligne). Ne corrige \
rien, n'ajoute rien. Mot illisible : écris [?] à sa place et mets sur=false."""


ZONE = "zone"  # « color » of a picture that shows several neighbouring marks together


def crop_label(mark_id: str, color: str) -> str:
    if color == ZONE:
        return f"marques voisines {mark_id} vues ensemble, agrandies (suis les flèches d'un bout à l'autre)"
    return f"marque {mark_id} ({color}) agrandie"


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
    if LEXICON:  # optional list of the author's terms (data/lexique.txt)
        out.append("Vocabulaire de l'auteur (orthographe exacte, à préférer pour un mot douteux) : " + LEXICON)
    return "\n".join(out)


CORRECTION_SYSTEM = """Une marque manuscrite n'a pas pu être appliquée au document Word. L'auteur a écrit une CONSIGNE qui dit \
quoi faire : elle est prioritaire sur toute lecture de l'image. Traduis la consigne en opérations, avec les mêmes types que \
pour les marques : supprimer, remplacer, inserer, deplacer, saut (nouveau paragraphe : ancre = ses premiers mots, position « avant »), reformuler (changement \
d'ordre : cible = passage complet, texte = passage final mot pour mot, barres = mots enlevés, ajouts = mots ajoutés), \
commentaire (renvoi interdit ici ; a_verifier seulement si la \
consigne elle-même est ambiguë). cible, ancre et dest_ancre : copie EXACTE de quelques mots de la liste des lignes fournie ; \
ligne / dest_ligne = identifiant de la ligne (L12). Un « commentaire » de la consigne devient une opération commentaire \
(texte = le commentaire). Si la consigne dit d'ignorer la marque, réponds par une liste d'opérations vide. Ne corrige rien \
d'autre."""


def correction_request(lines: list[dict], item: dict, instruction: str) -> str:
    out = ["Lignes de la page (identifiant · paragraphe · texte) :"]
    for ln in lines:
        para = f"¶{ln['para']}" if ln.get("para") is not None else "hors texte"
        out.append(f"{ln['id']} · {para} · {ln['text']}")
    out.append("")
    where = (item.get("line") or {}).get("id") or "?"
    out.append(f"Marque non appliquée (page {item.get('page')}, ligne proche {where}) : lu « {item.get('texte', '')} »"
               f"{', texte visé « ' + item['cible'] + ' »' if item.get('cible') else ''} ; raison : {item.get('raison', '')}.")
    out.append(f"CONSIGNE DE L'AUTEUR : {instruction}")
    return "\n".join(out)
