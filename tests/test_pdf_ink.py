"""Codes, footer stamp, page map, ink detection, page matching (added pages)."""
from __future__ import annotations

from pathlib import Path

from PIL import ImageDraw

from app import codes, ink
from app.docx_ops.textmodel import paragraph_texts
from app.interpret import match_pages
from app.pdf_ops import export, pagemap, stamp
from conftest import draw, make_docx, needs_soffice, word_box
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
    assert sorted(m.color for m in marks) == ["autre", "bleu", "rouge"]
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
