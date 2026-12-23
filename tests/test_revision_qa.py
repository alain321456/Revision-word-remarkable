"""QA 2026-12-20 (Word revision): whole words only, sign kept after a strike, capital on the right word, « // » on its
own line, a round never applied twice."""
from app.docx_ops.tracked import locate
from app.layer_read import check
from app.pdf_ops.pagemap import Line, Word
from app.script_read import Ink, TLine, read_page_script


def tl(lid, y, words, para=0, h=10):
    ws, x = [], 100.0
    for t in words:
        ws.append(Word(t, x, y, x + 6 * len(t), y + h))
        x += 6 * len(t) + 4
    return TLine(Line(lid, 0, ws[0].x0, y, ws[-1].x1, y + h, " ".join(words), para, 0, 0), ws)


class R:
    def __init__(self, ans):
        self.ans = ans

    def transcribe(self, images):
        return {i: self.ans for i, _ in images}


def W(lines):
    return {(t.line.id, w.text): w for t in lines for w in t.words}


def test_locate_whole_words_and_near_lines():
    text = "Sur le plateau rouge vif."
    assert locate(text, "la") is None and locate(text, "eau rou") is None
    assert locate(text, "plateau") == (7, 14)
    far = "La lente " + "x " * 120 + "fin du texte"
    assert locate(far, "lente", (200, 240)) is None  # far from the marked line: À vérifier, never applied there
    assert locate(far, "lente", (0, 40)) == (3, 8)


def test_second_opinion_needs_whole_words():
    class Op:
        type, ligne, cible, texte, ancre, position = "supprimer", "L1", "la", "", "", "apres"

    class Ln:
        class line:
            text = "Sur le plateau rouge vif."
    assert check(Op, {"L1": Ln}) == "mots absents de la ligne"
    Op.type, Op.cible, Op.texte, Op.ancre = "inserer", "", "très", "eau rou"
    assert check(Op, {"L1": Ln}) == "point d'insertion absent de la ligne"


def test_strike_leaves_the_comma():
    text = "Le transport des ions est essentiel, surtout ici. Fin rapide."
    L = [tl("L1", 100, text.split())]
    for word, want in (("essentiel,", "essentiel"), ("rapide.", "rapide")):
        b = W(L)[("L1", word)]
        edits, _ = read_page_script(R(("", True)), [Ink("rouge", [(b.x0 + 1, 105), (b.x1 - 5, 105.2)])], L, 0, False)
        assert edits[0]["type"] == "supprimer" and edits[0]["cible"] == want
    b = W(L)[("L1", "essentiel,")]
    edits, _ = read_page_script(R(("", True)), [Ink("rouge", [(b.x0 + 1, 105), (b.x1 + 1, 105.2)])], L, 0, False)
    assert edits[0]["cible"] == "essentiel,"  # the pen went through the comma too


def test_capital_goes_to_the_word_just_below():
    L = [tl("L1", 100, ["la", "cellule", "est"]), tl("L2", 112, ["dans", "europe", "et"]), tl("L3", 124, ["sans", "essai", "et"])]
    e2 = W(L)[("L2", "europe")]
    cap = Ink("noir", [(e2.x0 + 1, e2.y0 - 2), (e2.x0 + 1, e2.y0 - 9), (e2.x0 + 6, e2.y0 - 9), (e2.x0 + 1, e2.y0 - 5.5),
                       (e2.x0 + 5, e2.y0 - 5.5), (e2.x0 + 1, e2.y0 - 2), (e2.x0 + 6, e2.y0 - 2)])
    edits, _ = read_page_script(R(("E", True)), [cap], L, 0, False)
    assert [(e["type"], e["ligne"], e["cible"], e["texte"]) for e in edits] == [("remplacer", "L2", "europe", "Europe")]


def test_tall_double_slash_goes_to_its_own_line():
    L = [tl("L1", 100, ["alpha", "beta", "gamma", "delta"]), tl("L2", 113, ["epsilon", "zeta", "eta", "theta"]),
         tl("L3", 126, ["iota", "kappa"])]
    x, cy = W(L)[("L2", "zeta")].x0 - 2, 118
    inks = [Ink("rouge", [(x - 4, cy + 8), (x + 4, cy - 8)]), Ink("rouge", [(x, cy + 8), (x + 8, cy - 8)])]
    edits, _ = read_page_script(R(("", False)), inks, L, 0, False)
    assert [(e["type"], e["ligne"]) for e in edits] == [("saut", "L2")]
