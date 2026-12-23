"""« Script » reading: strikes, « // », arrows, capitals and numbered labels decided by the code from the tablet's
vectors; the AI (here a fake) only transcribes handwriting drawn alone."""
from __future__ import annotations

import json
import math
from pathlib import Path

from docx import Document

from app.docx_ops.textmodel import paragraph_texts
from app.llm.schemas import InsertPage
from app.llm.switch import EngineSwitch
from app.script_read import Ink, clusters, draw, is_arrow, strike_of
from revision_helpers import draw as draw_pdf
from revision_helpers import needs_soffice, word_box
from test_revision_loop import _loop, make_docx

TEXT = ["Le transport très rapide des ions est essentiel.",
        "Les canaux sodiques s'ouvrent pendant la dépolarisation de la membrane.",
        "La myéline accélère la conduction saltatoire."]


def _zigzag(x0, x1, y, amp=3.0, step=2.5):
    """A handwritten word: up and down along a baseline (never straight)."""
    pts, x, k = [], x0, 0
    while x <= x1:
        pts.append((x, y - amp if k % 2 else y + amp))
        x += step
        k += 1
    return pts


class Reader:
    """Transcribes by the width of the picture (each handwritten group of the test has its own width)."""

    def __init__(self):
        self.calls = []

    def transcribe(self, images):
        self.calls.append([i for i, _ in images])
        out = {}
        for i, img in images:
            w = img.width
            out[i] = ("M", True) if w < 90 else ("fort", True) if w < 160 else ("surtout chez l'adulte", True)
        return out

    def read_insert_page(self, img):
        return InsertPage()

    def read_page(self, *a):  # never called by the script reading
        raise AssertionError("pas de lecture de page entière")


def test_shapes():
    strike = Ink("rouge", [(10, 50), (60, 50.5)])
    word = Ink("noir", _zigzag(10, 40, 30))
    arrow = Ink("rouge", [(100, 100), (160, 80)])
    assert strike.straight > 0.99 and strike_of(word, []) is None
    assert is_arrow(arrow) and not is_arrow(word) and not is_arrow(Ink("noir", [(0, 0), (8, 1)]))
    groups = clusters([word, Ink("noir", _zigzag(44, 60, 30)), Ink("noir", _zigzag(10, 30, 90))])
    assert [len(g) for g in groups] == [2, 1]  # two words of one phrase together, a far one apart
    img = draw(groups[0])
    assert img.getextrema()[0] == 0 and img.width > 200  # black strokes, enlarged


def script_round(tmp_path: Path, reader):
    """A Word file sent, annotated with pen strokes (strike, writing above, // , arrow from the margin, capital), and
    received back with its strokes.json, read by the « script » engine with `reader`. Returns (loop, round row)."""
    switch = EngineSwitch(None, reader, tmp_path / "engine.json")
    switch.set("script")
    lp, sent = _loop(tmp_path, switch)
    make_docx(lp.s.docs_dir / "Chapitre 3.docx", TEXT)
    lp.tick()
    code = lp.db.one("SELECT * FROM documents")["code"]
    v1 = lp.vdir(code, 1) / "sent.pdf"

    tx0, ty0, tx1, ty1 = word_box(v1, 0, "très")
    ex0, ey0, ex1, ey1 = word_box(v1, 0, "essentiel")
    dx0, dy0, dx1, dy1 = word_box(v1, 0, "de", 0)
    mx0, my0, mx1, my1 = word_box(v1, 0, "membrane")
    px0, py0, px1, py1 = word_box(v1, 0, "pendant")
    lx0, ly0, lx1, ly1 = word_box(v1, 0, "La", 0)
    yx0, yy0, yx1, yy1 = word_box(v1, 0, "myéline")
    mid = lambda a, b: a + (b - a) * 0.55  # noqa: E731 — strikes go through the x-height
    m_letter = [(yx0 + 1, yy0 - 3), (yx0 + 1, yy0 - 11), (yx0 + 4, yy0 - 6), (yx0 + 7, yy0 - 11), (yx0 + 7, yy0 - 3)]
    strokes = [
        ("rouge", [(tx0 - 1, mid(ty0, ty1)), (tx1 + 1, mid(ty0, ty1))]),               # strike « très »…
        ("rouge", _zigzag(tx0 - 2, tx0 + 22, ty0 - 9, amp=2.5)),                       # …« fort » written above it
        ("rouge", [(dx0 - 1, mid(dy0, dy1)), (mx1 + 1, mid(my0, my1))]),               # strike « de la membrane. »
        ("rouge", [(px0 - 7, py1 - 1), (px0 - 3, py0 + 1)]),                           # « // » before « pendant »
        ("rouge", [(px0 - 4, py1 - 1), (px0 - 0.5, py0 + 1)]),
        ("rouge", _zigzag(ex1 + 70, ex1 + 130, ey0 - 30, amp=3)),                      # « surtout… » in the margin…
        ("rouge", [(ex1 + 68, ey0 - 26), (ex1 + 2, (ey0 + ey1) / 2)]),                 # …and its arrow to « essentiel. »
        ("rouge", [(lx0 - 1, mid(ly0, ly1)), (lx1 + 1, mid(ly0, ly1))]),               # strike « La »…
        ("rouge", m_letter),                                                           # …« M » above « myéline »
    ]
    draw_pdf(v1, lp.s.inbox_dir / f"REV-{code} v1 - Chapitre 3.pdf", {0: strokes})
    # what « Récupérer de la tablette » keeps beside the PDF: the strokes in points of the page
    (lp.s.inbox_dir / f"REV-{code} v1 - Chapitre 3.strokes.json").write_text(json.dumps({"pages": [
        {"source": 0, "w": 0, "h": 0, "strokes": [{"color": c, "hl": False, "pts": [list(p) for p in pts]}
                                                  for c, pts in strokes]}]}))
    lp.tick()
    lp.tick()
    return lp, lp.db.one("SELECT * FROM rounds")


@needs_soffice
def test_script_round(tmp_path: Path):
    reader = Reader()
    lp, r = script_round(tmp_path, reader)
    assert r["status"] == "APPLIQUE", r["message"]
    plan = json.loads((lp.rdir(r["id"]) / "plan.json").read_text(encoding="utf-8"))
    kinds = sorted((e["type"], e.get("cible") or e.get("ancre"), e.get("texte", "")) for e in plan["edits"])
    assert kinds == sorted([
        ("remplacer", "très", "fort"),
        ("supprimer", "de la membrane.", ""),
        ("saut", "pendant la dépolarisation", ""),
        ("inserer", "ions est essentiel.", "surtout chez l'adulte"),
        ("supprimer", "La", ""),
        ("remplacer", "myéline", "Myéline"),
    ]), kinds
    assert all(e["sur"] for e in plan["edits"])
    assert len(reader.calls) == 1 and len(reader.calls[0]) == 3  # only the three handwritten groups were read
    texts = paragraph_texts(Document(str(lp.s.docs_dir / "Chapitre 3.docx")).element.body)
    assert texts[0].startswith("Le transport fort rapide des ions est essentiel")
    assert "surtout chez l'adulte" in texts[0]
    assert any(t.startswith("Myéline accélère") for t in texts)
    assert any(t.startswith("pendant la dépolarisation") for t in texts)


def test_round_without_strokes_says_why(tmp_path: Path):
    from app import script_read
    from app.llm.claude import LLMError
    import pytest
    (tmp_path / "r").mkdir()
    with pytest.raises(LLMError, match="traits de la tablette"):
        script_read.analyze(Reader(), tmp_path, tmp_path / "r" / "returned.pdf", "X", 1, tmp_path / "r")
    assert math.isclose(Ink("noir", [(0, 0), (3, 4)]).chord, 5.0)


def _tl(lid, y, words, para=0):
    from app.pdf_ops.pagemap import Line, Word
    from app.script_read import TLine
    ws, x = [], 100.0
    for t in words:
        ws.append(Word(t, x, y, x + 6 * len(t), y + 10))
        x += 6 * len(t) + 4
    return TLine(Line(lid, 0, ws[0].x0, y, ws[-1].x1, y + 10, " ".join(words), para, 0, 0), ws)


def test_two_line_strike_replaced_by_numbered_block():
    from app.script_read import read_page_script
    l1, l2 = _tl("L1", 100, ["one", "with", "low", "exposure"]), _tl("L2", 115, ["additives", "from", "foods."])
    w = {x.text: x for x in l1.words + l2.words}
    y1, y2 = 105.5, 120.5
    inks = [Ink("rouge", [(w["low"].x0 - 1, y1), (w["exposure"].x1 + 1, y1)]),
            Ink("rouge", [(w["additives"].x0 - 1, y2), (w["from"].x1 + 1, y2)]),
            Ink("rouge", [(w["low"].x0, 93), (w["low"].x0 + 2, 90), (w["low"].x0 + 2, 97)]),     # « 1) » by the strike
            Ink("rouge", _zigzag(400, 470, 60))]                                                  # « 1) to emulsifiers »

    class R:
        def transcribe(self, images):
            return {i: (("1)", True) if img.width < 90 else ("1) to emulsifiers", True)) for i, img in images}
    edits, marks = read_page_script(R(), inks, [l1, l2], 0, False)
    assert [(e["type"], e["cible"], e["texte"]) for e in edits] == [("remplacer", "low exposure additives from", "to emulsifiers")]
    assert len(marks) == 3
