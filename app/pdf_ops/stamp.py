"""Small grey code at the bottom left of every page (« REV-a3f2 v2 p3/12 »): links each annotated page back to its version
and page, even when pages are added on the tablet. Plain PDF operators through pypdf (Helvetica, no font to embed)."""
from __future__ import annotations

from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from ..codes import footer

FONT_SIZE = 7
MARGIN_PT = 18


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _overlay(writer: PdfWriter, left: float, bottom: float, width: float, height: float, text: str):
    page = writer.add_blank_page(width, height)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica"),
                             NameObject("/Encoding"): NameObject("/WinAnsiEncoding")})
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/RWF1"): writer._add_object(font)})})
    stream = DecodedStreamObject()
    x, y = left + MARGIN_PT, bottom + 8
    stream.set_data(f"q 0.5 g BT /RWF1 {FONT_SIZE} Tf {x:.2f} {y:.2f} Td ({_esc(text)}) Tj ET Q".encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    return page


def stamp(src: Path, dst: Path, code: str, n: int) -> int:
    """Write dst = src with the code on every page; returns the number of pages."""
    reader = PdfReader(str(src))
    out = PdfWriter()
    scratch = PdfWriter()
    total = len(reader.pages)
    for i, page in enumerate(reader.pages, 1):
        box = page.cropbox
        ov = _overlay(scratch, float(box.left), float(box.bottom), float(box.right), float(box.top),
                      footer(code, n, i, total))
        out.add_page(page).merge_page(ov)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with open(dst, "wb") as f:
        out.write(f)
    return total
