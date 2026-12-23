"""Display copy of the Word file: what goes to the tablet.

From the master .docx (which keeps the tracked changes and comments for the user), a copy is made where:
- every tracked change is accepted (w:del / w:moveFrom removed, w:ins / w:moveTo unwrapped, formatting changes dropped);
  paragraph-mark changes are dropped too, so the paragraphs stay exactly the paragraphs of the accepted view (textmodel);
- this round's insertions (agent author + round date) are shaded pale blue; a deletion of this round shades the
  character right after it (or before it at the end of a paragraph), a small blue mark where text disappeared;
- the text under a « ⚠ À vérifier » comment (verify author) is shaded pale orange;
- all comments are removed (the user does not want to see them on the tablet).
The text of the display copy is therefore exactly the accepted text of the master: the page map built from its PDF stays valid
for the master as long as the user does not change the file meanwhile.
"""
from __future__ import annotations

from pathlib import Path

from docx import Document
from lxml import etree

from .textmodel import body_paragraphs, model, offset_of, q, runs_in_range, shade

CHANGED = "CFE4FF"  # pale blue (user choice, 2026-12-13)
ORANGE = "FFD9B3"
_MARK = q("bookmarkStart")


def _unwrap(el) -> None:
    parent = el.getparent()
    i = parent.index(el)
    for k, child in enumerate(list(el)):
        parent.insert(i + k, child)
    parent.remove(el)


def _accept_all(root, author: str | None, date: str | None) -> list:
    """Accept every tracked change under root; returns the w:r of this round's insertions (to shade)."""
    fresh = []
    for el in list(root.iter(q("del"), q("moveFrom"))):
        parent = el.getparent()
        if parent is None:
            continue
        if parent.tag == q("rPr"):  # deleted paragraph mark: keep the paragraph as it is
            parent.remove(el)
            continue
        if author and el.get(q("author")) == author and el.get(q("date")) == date:
            marker = etree.Element(_MARK)
            marker.set(q("id"), "-77")
            marker.set(q("name"), "_rev_deleted")
            el.addprevious(marker)
        parent.remove(el)
    for el in list(root.iter(q("ins"), q("moveTo"))):
        parent = el.getparent()
        if parent is None:
            continue
        if parent.tag == q("rPr"):  # inserted paragraph mark
            parent.remove(el)
            continue
        if author and el.get(q("author")) == author and el.get(q("date")) == date:
            fresh.extend(el.iter(q("r")))
        _unwrap(el)
    for tag in ("rPrChange", "pPrChange", "sectPrChange", "tblPrChange", "trPrChange", "tcPrChange", "tblGridChange",
                "numberingChange"):
        for el in list(root.iter(q(tag))):
            el.getparent().remove(el)
    for tag in ("moveFromRangeStart", "moveFromRangeEnd", "moveToRangeStart", "moveToRangeEnd"):
        for el in list(root.iter(q(tag))):
            el.getparent().remove(el)
    return fresh


def _shade_deletion_marks(body) -> None:
    for p in body_paragraphs(body):
        marks = [m for m in p.iter(_MARK) if m.get(q("name")) == "_rev_deleted"]
        if not marks:
            continue
        offsets = [offset_of(p, m) for m in marks]
        for m in marks:
            m.getparent().remove(m)
        n = len(model(p).text)
        for off in offsets:
            if n == 0:
                continue
            a = off if off < n else n - 1
            for r in runs_in_range(p, a, a + 1):
                shade(r, CHANGED)


def _shade_comment(body, cid: str, fill: str) -> None:
    """Shade the text between commentRangeStart and commentRangeEnd of comment cid (may span paragraphs)."""
    paras = body_paragraphs(body)
    start = next((e for e in body.iter(q("commentRangeStart")) if e.get(q("id")) == cid), None)
    end = next((e for e in body.iter(q("commentRangeEnd")) if e.get(q("id")) == cid), None)
    if start is None or end is None:
        return
    inside = False
    for p in paras:
        has_start = any(e is start for e in p.iter(q("commentRangeStart")))
        has_end = any(e is end for e in p.iter(q("commentRangeEnd")))
        if not (inside or has_start):
            continue
        a = offset_of(p, start) if has_start else 0
        b = offset_of(p, end) if has_end else len(model(p).text)
        for r in runs_in_range(p, a, b):
            shade(r, fill)
        inside = not has_end
        if has_end:
            return


def _strip_comments(root) -> None:
    for tag in ("commentRangeStart", "commentRangeEnd"):
        for el in list(root.iter(q(tag))):
            el.getparent().remove(el)
    for ref in list(root.iter(q("commentReference"))):
        r = ref.getparent()
        r.remove(ref)
        if r.tag == q("r") and not [c for c in r if c.tag != q("rPr")]:
            r.getparent().remove(r)


def _verify_comment_ids(doc, verify_author: str) -> list[str]:
    try:
        comments = list(doc.comments)
    except Exception:  # noqa: BLE001 — no comments part
        return []
    out = []
    for c in comments:
        if c.author == verify_author:
            out.append(str(c.comment_id))
    return out


def make_display_copy(master: Path, dst: Path, author: str | None, date: str | None, verify_author: str) -> None:
    doc = Document(str(master))
    body = doc.element.body
    for cid in _verify_comment_ids(doc, verify_author):
        _shade_comment(body, cid, ORANGE)
    fresh = _accept_all(body, author, date)
    for r in fresh:
        if r.getparent() is not None:
            shade(r, CHANGED)
    _shade_deletion_marks(body)
    _strip_comments(body)
    for part in doc.part.package.iter_parts():  # headers / footers: accept, no shading
        el, name = getattr(part, "_element", None), str(part.partname)
        if el is not None and ("/word/header" in name or "/word/footer" in name):
            _accept_all(el, None, None)
            _strip_comments(el)
    dst.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(dst))
