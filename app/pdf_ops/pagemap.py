"""Page map: for every line of the PDF sent to the tablet, its position on the page and the Word paragraph (and character
span in that paragraph) it comes from. This is the bridge between a pen mark (x, y on a page) and the text of the .docx.

Built from the PDF itself (pypdfium2 text layer) aligned word by word with the accepted text of the display copy's
paragraphs (difflib, page by page in a moving window: the order is the same, Word only adds headers, footers, page numbers).
Coordinates are PDF points with the origin at the TOP left of the page.
"""
from __future__ import annotations

import difflib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..codes import FOOTER_RE
from ..docx_ops.tracked import normalize


@dataclass
class Word:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    newline: bool = False  # a line break precedes this word in the text layer


@dataclass
class Line:
    id: str
    page: int
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    para: int | None = None
    start: int | None = None
    end: int | None = None


@dataclass
class PageInfo:
    index: int
    width: float
    height: float
    lines: list[Line] = field(default_factory=list)


def _key(token: str) -> str:
    n, _ = normalize(token)
    k = re.sub(r"\W+", "", n)
    return k or n


def open_pdf(path: Path):
    import pypdfium2 as pdfium
    return pdfium.PdfDocument(str(path))


def page_words(page) -> list[Word]:
    tp = page.get_textpage()
    try:
        n = tp.count_chars()
        if not n:
            return []
        text = tp.get_text_range(0, n)
        if len(text) != n:
            text = "".join(tp.get_text_range(i, 1) or " " for i in range(n))
        height = page.get_height()
        words: list[Word] = []
        cur: Word | None = None
        newline = False
        for i, ch in enumerate(text):
            if ch.isspace() or ch in "￾\x00":
                if ch in "\r\n":
                    newline = True
                if cur:
                    words.append(cur)
                    cur = None
                continue
            left, bottom, right, top = tp.get_charbox(i)
            y0, y1 = height - top, height - bottom
            if cur is None:
                cur = Word(ch, left, y0, right, y1, newline)
                newline = False
            else:
                cur.text += ch
                cur.x0, cur.y0 = min(cur.x0, left), min(cur.y0, y0)
                cur.x1, cur.y1 = max(cur.x1, right), max(cur.y1, y1)
        if cur:
            words.append(cur)
        return words
    finally:
        tp.close()


def page_text(page) -> str:
    tp = page.get_textpage()
    try:
        n = tp.count_chars()
        return tp.get_text_range(0, n) if n else ""
    finally:
        tp.close()


def group_lines(words: list[Word], page_index: int) -> list[tuple[Line, list[Word]]]:
    out: list[tuple[Line, list[Word]]] = []
    cur: list[Word] = []

    def close():
        if cur:
            ln = Line("", page_index, min(w.x0 for w in cur), min(w.y0 for w in cur), max(w.x1 for w in cur),
                      max(w.y1 for w in cur), " ".join(w.text for w in cur))
            out.append((ln, list(cur)))
            cur.clear()

    for w in words:
        if cur:
            top, bottom = min(x.y0 for x in cur), max(x.y1 for x in cur)
            mid = (w.y0 + w.y1) / 2
            if w.newline or not (top - 1 <= mid <= bottom + 1) or w.x0 < cur[-1].x0 - 2:
                close()
        cur.append(w)
    close()
    return out


def build(pdf_path: Path, paragraphs: list[str]) -> list[PageInfo]:
    """Page map of pdf_path for the given paragraph texts (accepted view, same order as textmodel.body_paragraphs)."""
    tokens: list[tuple[str, int, int, int]] = []  # key, paragraph, start, end
    for pi, text in enumerate(paragraphs):
        for m in re.finditer(r"\S+", text):
            tokens.append((_key(m.group()), pi, m.start(), m.end()))
    keys = [t[0] for t in tokens]
    pdf = open_pdf(pdf_path)
    pages: list[PageInfo] = []
    cursor = 0
    try:
        for idx in range(len(pdf)):
            page = pdf[idx]
            info = PageInfo(idx, page.get_width(), page.get_height())
            grouped = [(ln, ws) for ln, ws in group_lines(page_words(page), idx) if not FOOTER_RE.search(ln.text)]
            flat = [(li, w) for li, (_, ws) in enumerate(grouped) for w in ws]
            pkeys = [_key(w.text) for _, w in flat]
            hi = min(len(keys), cursor + 3 * len(pkeys) + 200)
            window = keys[cursor:hi]
            matched: dict[int, int] = {}
            if pkeys and window:
                sm = difflib.SequenceMatcher(None, pkeys, window, autojunk=False)
                for a, b, size in sm.get_matching_blocks():
                    for k in range(size):
                        matched[a + k] = cursor + b + k
                if matched:
                    cursor = max(matched.values()) + 1
            per_line: dict[int, list[int]] = {}
            for wi, (li, _) in enumerate(flat):
                if wi in matched:
                    per_line.setdefault(li, []).append(matched[wi])
            for li, (ln, _) in enumerate(grouped):
                ln.id = f"L{li + 1}"
                toks = per_line.get(li)
                if toks:
                    paras = [tokens[t][1] for t in toks]
                    para = max(set(paras), key=paras.count)
                    mine = [tokens[t] for t in toks if tokens[t][1] == para]
                    ln.para, ln.start, ln.end = para, min(t[2] for t in mine), max(t[3] for t in mine)
                info.lines.append(ln)
            pages.append(info)
    finally:
        pdf.close()
    _fill_line_edges(pages, paragraphs)
    return pages


def _fill_line_edges(pages: list[PageInfo], paragraphs: list[str]) -> None:
    """Spans cover whole paragraphs: a line starts where the previous line of the same paragraph ended."""
    lines = [ln for p in pages for ln in p.lines if ln.para is not None]
    for i, ln in enumerate(lines):
        prev = lines[i - 1] if i else None
        if prev is not None and prev.para == ln.para:
            if ln.start > prev.end:
                ln.start = prev.end
        elif not paragraphs[ln.para][:ln.start].strip():
            ln.start = 0


def save(pages: list[PageInfo], path: Path) -> None:
    path.write_text(json.dumps([{**{k: v for k, v in asdict(p).items() if k != "lines"},
                                 "lines": [asdict(ln) for ln in p.lines]} for p in pages], ensure_ascii=False),
                    encoding="utf-8")


def load(path: Path) -> list[PageInfo]:
    out = []
    for p in json.loads(path.read_text(encoding="utf-8")):
        out.append(PageInfo(p["index"], p["width"], p["height"], [Line(**ln) for ln in p["lines"]]))
    return out


def render(pdf_path: Path, index: int, dpi: int = 150):
    """PIL RGB image of one page."""
    pdf = open_pdf(pdf_path)
    try:
        return pdf[index].render(scale=dpi / 72).to_pil().convert("RGB")
    finally:
        pdf.close()
