"""Helpers of the reMarkable revision tests (same as agent-taches/tests/revision_helpers.py, Personal-projects repository). Word files, « pen » strokes drawn into a PDF like the tablet's export, a fake Claude."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest
from docx import Document
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

HAS_SOFFICE = bool(shutil.which("soffice") or Path(r"C:\Program Files\LibreOffice\program\soffice.exe").exists())
needs_soffice = pytest.mark.skipif(not HAS_SOFFICE, reason="LibreOffice absent (export PDF de test)")

RGB = {"rouge": (0.85, 0.12, 0.12), "bleu": (0.12, 0.25, 0.85), "noir": (0.1, 0.1, 0.1)}


def make_docx(path: Path, paragraphs: list[str]) -> Path:
    d = Document()
    for t in paragraphs:
        d.add_paragraph(t)
    d.save(str(path))
    return path


def word_box(pdf: Path, page: int, word: str, nth: int = 0) -> tuple[float, float, float, float]:
    """Box (top-left origin, points) of a word of the PDF."""
    from app.pdf_ops import pagemap
    doc = pagemap.open_pdf(pdf)
    try:
        hits = [w for w in pagemap.page_words(doc[page]) if w.text.strip(".,;:") == word]
    finally:
        doc.close()
    w = hits[nth]
    return w.x0, w.y0, w.x1, w.y1


def draw(src: Path, dst: Path, strokes: dict[int, list[tuple[str, list[tuple[float, float]]]]],
         insert_after: dict[int, list[tuple[str, list[tuple[float, float]]]]] | None = None) -> None:
    """Copy src to dst with pen strokes (polylines, top-left coordinates) on pages, and added pages after some pages."""
    reader = PdfReader(str(src))
    out = PdfWriter()

    def ops(height, items):
        parts = ["q 1 J 1 j 2.2 w"]
        for color, pts in items:
            r, g, b = RGB[color]
            parts.append(f"{r} {g} {b} RG")
            parts.append(f"{pts[0][0]:.2f} {height - pts[0][1]:.2f} m " +
                         " ".join(f"{x:.2f} {height - y:.2f} l" for x, y in pts[1:]) + " S")
        parts.append("Q")
        return " ".join(parts).encode()

    scratch = PdfWriter()

    def overlay(width, height, items):
        ov = scratch.add_blank_page(width, height)
        st = DecodedStreamObject()
        st.set_data(ops(height, items))
        ov[NameObject("/Contents")] = scratch._add_object(st)
        return ov

    for i, page in enumerate(reader.pages):
        w, h = float(page.mediabox.right), float(page.mediabox.top)
        added = out.add_page(page)
        if i in strokes:
            added.merge_page(overlay(w, h, strokes[i]))
        if insert_after and i in insert_after:
            blank = out.add_blank_page(w, h)
            blank.merge_page(overlay(w, h, insert_after[i]))
    with open(dst, "wb") as f:
        out.write(f)


class FakeClaude:
    """Stands in for Claude: `pages` decides the answer from the lines and marks it is given."""

    def __init__(self, pages=None, inserts=None, correct=None):
        self.correct = correct
        self.pages = pages
        self.inserts = inserts or {}
        self.calls = []

    def read_page(self, page_img, crops, lines, marks, group, has_insert_pages):
        from app.llm.schemas import PageEdits
        self.calls.append(("page", lines, marks, group, has_insert_pages))
        return PageEdits.model_validate({"edits": self.pages(lines, [m for m in marks if m["id"] in group])
                                         if self.pages else []})

    def read_correction(self, images, lines, item, instruction):
        from app.llm.schemas import PageEdits
        self.calls.append(("correction", instruction))
        return PageEdits.model_validate({"edits": self.correct(lines, item, instruction) if self.correct else []})

    def read_insert_page(self, img):
        from app.llm.schemas import InsertPage
        self.calls.append(("insert",))
        return InsertPage.model_validate({"renvois": [{"numero": k, "texte": v} for k, v in self.inserts.items()]})
