"""Copie des tests de Revision-word-remarkable pour l'outil « reMarkable » (app/revision)."""
from __future__ import annotations

from pathlib import Path

from PIL import ImageDraw

from app import codes, ink
from app.docx_ops.textmodel import paragraph_texts
from app.interpret import match_pages
from app.pdf_ops import export, pagemap, stamp
from revision_helpers import draw, make_docx, needs_soffice, word_box
from docx import Document


def test_codes():
    c = codes.new_code({"abcd"})
    assert len(c) == 4 and c != "abcd"
    name = codes.pdf_name("a3f2", 2, "Chapitre 3 : l'influx / nerveux")
    assert name == "REV-a3f2 v2 - Chapitre 3 l influx nerveux.pdf"
    assert codes.parse_name(name) == ("a3f2", 2)
    assert codes.parse_name("rev-A3F2_v12.pdf") == ("a3f2", 12)
    assert codes.parse_name("Notes.pdf") is None
    assert codes.parse_footer("bla REV-a3f2 v2 p3/12") == ("a3f2", 2, 3)


PARAS = [f"Paragraphe {i}. " + "Le potentiel d'action se propage le long de l'axone myélinisé. " * (3 + i % 4)
         for i in range(30)]


@needs_soffice
def test_stamp_and_page_map(tmp_path: Path):
    docx = make_docx(tmp_path / "d.docx", PARAS)
    export.to_pdf(docx, tmp_path / "raw.pdf", "libreoffice")
    n = stamp.stamp(tmp_path / "raw.pdf", tmp_path / "sent.pdf", "a3f2", 1)
    assert n >= 2
    pdf = pagemap.open_pdf(tmp_path / "sent.pdf")
    try:
        assert codes.parse_footer(pagemap.page_text(pdf[n - 1])) == ("a3f2", 1, n)
    finally:
        pdf.close()
    paras = paragraph_texts(Document(str(docx)).element.body)
    pages = pagemap.build(tmp_path / "sent.pdf", paras)
    lines = [ln for p in pages for ln in p.lines]
    assert all(ln.para is not None for ln in lines)  # the stamp is not a line of the text
    for ln in lines:
        assert paras[ln.para][ln.start:ln.end].split()[-1] == ln.text.split()[-1]
    # every paragraph is covered from start to end by its lines
    for i, text in enumerate(paras):
        mine = [ln for ln in lines if ln.para == i]
        assert mine[0].start == 0 and mine[-1].end == len(text.rstrip())
    pagemap.save(pages, tmp_path / "pm.json")
    assert pagemap.load(tmp_path / "pm.json")[0].lines[0] == pages[0].lines[0]


@needs_soffice
def test_ink_colors_and_added_pages(tmp_path: Path):
    docx = make_docx(tmp_path / "d.docx", PARAS)
    export.to_pdf(docx, tmp_path / "raw.pdf", "libreoffice")
    stamp.stamp(tmp_path / "raw.pdf", tmp_path / "sent.pdf", "a3f2", 1)
    x0, y0, x1, y1 = word_box(tmp_path / "sent.pdf", 0, "Paragraphe", 1)
    mid = (y0 + y1) / 2
    draw(tmp_path / "sent.pdf", tmp_path / "back.pdf",
         {0: [("rouge", [(x0, mid), (x1, mid)]), ("bleu", [(x0, y1 + 30), (x1 + 50, y1 + 30)]),
              ("noir", [(30, 300), (34, 340)])]},
         insert_after={0: [("noir", [(80, 100), (300, 100)])]})
    assert match_pages(tmp_path / "back.pdf", tmp_path / "sent.pdf", "a3f2", 1)[:3] == [0, None, 1]
    o = pagemap.render(tmp_path / "sent.pdf", 0, 150)
    a = pagemap.render(tmp_path / "back.pdf", 0, 150)
    marks = ink.detect(o, a, 150)
    assert sorted(m.color for m in marks) == ["bleu", "noir", "rouge"]
    red = next(m for m in marks if m.color == "rouge")
    assert abs(red.x0 - x0) < 4 and abs(red.x1 - x1) < 4 and red.y0 <= mid + 3 and red.y1 >= mid - 3
    assert ink.detect(o, o.copy(), 150) == []


def test_ink_ignores_a_small_shift_of_the_page():
    from PIL import Image
    o = Image.new("RGB", (600, 800), "white")
    d = ImageDraw.Draw(o)
    for y in range(80, 700, 22):
        d.text((60, y), "Le potentiel d'action se propage le long de l'axone.", fill="black")
    a = o.transform(o.size, Image.AFFINE, (1, 0, -2, 0, 1, -1), fillcolor="white")
    ImageDraw.Draw(a).line((100, 300, 220, 300), fill=(210, 40, 40), width=3)
    marks = ink.detect(o, a, 150)
    assert [m.color for m in marks] == ["rouge"]


def test_specks_in_the_margin_are_ignored_but_accents_kept():
    from app.interpret import drop_specks
    from app.pdf_ops.pagemap import Line
    lines = [Line("L1", 0, 72, 100, 400, 112, "Le potentiel d'action", 0, 0, 21)]
    marks = [ink.Mark("M1", "noir", 20, 300, 23, 302, 9),        # speck in the left margin, far from text: ignored
             ink.Mark("M2", "rouge", 150, 96, 153, 99, 7),       # tiny tick on the line (accent): kept
             ink.Mark("M3", "noir", 402, 108, 405, 113, 8),      # comma right after the line: kept
             ink.Mark("M4", "rouge", 500, 300, 560, 304, 90)]    # real stroke in the margin: kept
    kept = drop_specks(marks, lines)
    assert [m.color for m in kept] == ["rouge", "noir", "rouge"] and [m.id for m in kept] == ["M1", "M2", "M3"]


def _m(i, x0, y0, x1, y1, color="noir"):
    return ink.Mark(f"M{i}", color, x0, y0, x1, y1, 10)


def test_neighbouring_marks_stay_in_the_same_call():
    from app.interpret import group_marks
    far = [_m(i, 50, 40 * i, 80, 40 * i + 5) for i in range(1, 10)]  # 9 separate marks…
    linked = [_m(10, 50, 400, 90, 405), _m(11, 92, 395, 120, 420), _m(12, 125, 410, 200, 425)]  # …then strike + arrow + text
    calls = group_marks(far + linked)
    assert [sorted(m.id for c in call for m in c) for call in calls] == [sorted(m.id for m in far), ["M10", "M11", "M12"]]
    assert calls[1] == [linked]
    chain = [_m(i, 10 * i, 50, 10 * i + 9, 60) for i in range(45)]  # a chain too long for one call is cut, nothing lost
    calls = group_marks(chain)
    assert sorted(m.id for call in calls for c in call for m in c) == sorted(m.id for m in chain)
    assert max(sum(map(len, call)) for call in calls) <= 18


def test_the_colour_decides_between_correction_and_comment():
    from app.interpret import colour_rule
    of = {"R": "rouge", "N": "noir", "B": "bleu", "V": "autre"}

    def rule(kind, marks, **kw):
        return colour_rule({"type": kind, "marques": list(marks), "texte": "", "cible": "", "sur": True, **kw}, of)
    for marks in ("R", "N", "RN"):
        d = rule("commentaire", marks, texte="original")
        assert d["type"] == "a_verifier" and d["texte"] == "original" and d["sur"] is False
        assert rule("supprimer", marks)["type"] == "supprimer"
    assert rule("commentaire", "B")["type"] == "commentaire"
    d = rule("inserer", "B", texte="à préciser", ancre="les ions")
    assert (d["type"], d["cible"], d["texte"]) == ("commentaire", "les ions", "à préciser")
    assert rule("supprimer", "B")["type"] == "a_verifier"
    assert rule("remplacer", "RB", texte="note bleue")["type"] == "a_verifier"  # never blue text in a correction
    assert rule("commentaire", "RB", texte="x")["marques"] == ["B"]  # the red mark is not swallowed by the comment
    assert rule("supprimer", "V")["type"] == "a_verifier" and rule("supprimer", "")["type"] == "a_verifier"


def test_one_change_read_by_two_calls_is_applied_once():
    from app.interpret import merge_calls

    def e(call, kind, marks, own=1, **kw):
        return {"call": call, "own": own, "type": kind, "page": 0, "ligne": "L3", "marques": marks, "sur": True, "cible": "",
                "texte": "", "ancre": "", "position": "apres", **kw}
    out = merge_calls([e(0, "inserer", ["M1", "M2"], 2, texte="bien", ancre="très"),
                       e(1, "inserer", ["M2", "M3"], 1, texte="bien", ancre="rapide", position="avant")])
    assert len(out) == 1 and out[0]["ancre"] == "très" and out[0]["marques"] == ["M1", "M2", "M3"]
    out = merge_calls([e(0, "inserer", ["M1"], texte="bien", ancre="x"), e(1, "remplacer", ["M1", "M2"], texte="bien", cible="mal")])
    assert [x["type"] for x in out] == ["remplacer"]
    out = merge_calls([e(0, "remplacer", ["M1", "M2"], texte="to emulsifiers and thickeners", cible="a"),
                       e(1, "a_verifier", ["M2"], texte="and thickeners", sur=False),
                       e(1, "a_verifier", ["M2"], texte="autre chose", sur=False)])
    assert [x["texte"] for x in out] == ["to emulsifiers and thickeners", "autre chose"]
    # the reading that strikes is kept, with its doubt
    out = merge_calls([e(0, "inserer", ["M2"], texte="nouveau"),
                       e(1, "remplacer", ["M1", "M2"], cible="ancien", texte="nouveau", sur=False)])
    assert [(x["type"], x["sur"]) for x in out] == [("remplacer", False)]
    # two destinations, two replaced passages: the user decides
    out = merge_calls([e(0, "deplacer", ["M1", "M2"], cible="mot", dest_ligne="L3", dest_ancre="ici"),
                       e(1, "deplacer", ["M2"], cible="mot", dest_ligne="L7", dest_ancre="la")])
    assert len(out) == 1 and out[0]["sur"] is False
    out = merge_calls([e(0, "remplacer", ["M1"], cible="un", texte="x"), e(1, "remplacer", ["M1"], cible="deux", texte="x")])
    assert len(out) == 1 and out[0]["sur"] is False
    out = merge_calls([e(0, "remplacer", ["M1"], 2, cible="the", texte="2)"), e(1, "remplacer", ["M1"], cible="the other", texte="2)")])
    assert [(x["cible"], x["sur"]) for x in out] == [("the other", True)]
    out = merge_calls([e(0, "supprimer", ["M1", "M2"], cible="the other"), e(1, "supprimer", ["M1", "M5"], cible="the"),
                       e(2, "supprimer", ["M1", "M2", "M3"], cible="the other with")])
    assert len(out) == 1 and set(out[0]["marques"]) == {"M1", "M2", "M3", "M5"}
    two = [e(0, "supprimer", ["M1"], cible="ligne une"), e(1, "supprimer", ["M1"], cible="ligne deux")]
    assert len(merge_calls(two)) == 2  # one strike over two lines


def test_partial_reading_of_the_same_strike_is_dropped():
    from app.interpret import drop_contained

    def e(cible, texte, marks, kind="remplacer"):
        return {"type": kind, "page": 0, "ligne": "L3", "cible": cible, "texte": texte, "marques": marks}
    out = drop_contained([e("the", "2)", ["M8"]), e("the other with", "2)", ["M8", "M9"]), e("the", "", ["M12"], "supprimer")])
    assert [(x["cible"], x["marques"]) for x in out] == [("the other with", ["M8", "M9"]), ("the", ["M12"])]
    both = [e("the", "a", ["M8"]), e("the other with", "2)", ["M8"])]  # different texts: both kept
    assert len(drop_contained(both)) == 2
