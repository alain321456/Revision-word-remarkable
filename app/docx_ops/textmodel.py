"""Accepted view of a Word body: the paragraphs and their visible text, as the reader sees it once every tracked change is
accepted (text inside w:del / w:moveFrom is hidden, text inside w:ins / w:moveTo is shown).

A paragraph's text is the concatenation of its visible runs: w:t → its text, w:tab → "\t", w:br / w:cr → "\n",
w:noBreakHyphen → "-". Offsets used everywhere in the app are offsets in this text. Splitting a run at an offset keeps its
formatting (the w:rPr is copied), so any character range can be turned into whole runs before it is marked.
Paragraphs of text boxes (w:txbxContent) are left out: they are not in the reading order of the page.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass

from lxml import etree

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def q(tag: str) -> str:
    return f"{{{W}}}{tag}"


HIDDEN = {q("del"), q("moveFrom")}
TEXT_LEN = {q("tab"): "\t", q("br"): "\n", q("cr"): "\n", q("noBreakHyphen"): "-"}


@dataclass
class Seg:
    run: etree._Element
    start: int
    end: int


@dataclass
class Para:
    elm: etree._Element
    text: str
    segs: list[Seg]


def _ancestor_in(el, tags: set, stop) -> bool:
    p = el.getparent()
    while p is not None and p is not stop:
        if p.tag in tags:
            return True
        p = p.getparent()
    return False


def body_paragraphs(body) -> list[etree._Element]:
    """All w:p of the body in reading order (tables included), text boxes excluded."""
    return [p for p in body.iter(q("p")) if not _ancestor_in(p, {q("txbxContent")}, body)]


def _owner_p(el):
    p = el.getparent()
    while p is not None and p.tag != q("p"):
        p = p.getparent()
    return p


def piece_text(c) -> str:
    if c.tag == q("t"):
        return c.text or ""
    return TEXT_LEN.get(c.tag, "")


def run_text(r) -> str:
    return "".join(piece_text(c) for c in r)


def visible_runs(p) -> list[etree._Element]:
    return [r for r in p.iter(q("r")) if _owner_p(r) is p and not _ancestor_in(r, HIDDEN, p)]


def model(p) -> Para:
    segs, pos, parts = [], 0, []
    for r in visible_runs(p):
        t = run_text(r)
        segs.append(Seg(r, pos, pos + len(t)))
        parts.append(t)
        pos += len(t)
    return Para(p, "".join(parts), segs)


def paragraph_texts(body) -> list[str]:
    return [model(p).text for p in body_paragraphs(body)]


def preserve(t) -> None:
    if t.tag == q("t"):
        t.set(XML_SPACE, "preserve")


def split_run(r, k: int):
    """Split run r at character k (0 < k < len): r keeps [0, k), the new run (returned, placed right after) gets [k, ...)."""
    clone = copy.deepcopy(r)
    content = [c for c in r if c.tag != q("rPr")]
    ccontent = [c for c in clone if c.tag != q("rPr")]
    pos = 0
    for c, cc in zip(content, ccontent):
        n = len(piece_text(c))
        if pos + n <= k:
            clone.remove(cc)
        elif pos >= k:
            r.remove(c)
        else:  # only a w:t can straddle the split
            off = k - pos
            c.text, cc.text = (c.text or "")[:off], (c.text or "")[off:]
            preserve(c)
            preserve(cc)
        pos += n
    r.addnext(clone)
    return clone


def split_at(p, offset: int) -> None:
    """Make sure a run boundary exists at offset (no-op at 0, at the end, or already on a boundary)."""
    for s in model(p).segs:
        if s.start < offset < s.end:
            split_run(s.run, offset - s.start)
            return


def runs_in_range(p, a: int, b: int) -> list[etree._Element]:
    """Visible runs covering exactly [a, b) after splitting at a and b."""
    split_at(p, a)
    split_at(p, b)
    return [s.run for s in model(p).segs if s.start >= a and s.end <= b and s.end > s.start]


def offset_of(p, target) -> int:
    """Number of visible characters before element target (in document order) within paragraph p."""
    pos = 0
    vis = {id(r) for r in visible_runs(p)}
    for el in p.iter():
        if el is target:
            return pos
        parent = el.getparent()
        if parent is not None and parent.tag == q("r") and id(parent) in vis:
            pos += len(piece_text(el))
    return pos


# Order of the children of w:rPr (CT_RPr): Word may refuse a file whose rPr children are out of order.
RPR_ORDER = ["rStyle", "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps", "strike", "dstrike", "outline", "shadow",
             "emboss", "imprint", "noProof", "snapToGrid", "vanish", "webHidden", "color", "spacing", "w", "kern",
             "position", "sz", "szCs", "highlight", "u", "effect", "bdr", "shd", "fitText", "vertAlign", "rtl", "cs", "em",
             "lang", "eastAsianLayout", "specVanish", "oMath", "rPrChange"]


def ensure_rpr(r):
    rpr = r.find(q("rPr"))
    if rpr is None:
        rpr = etree.Element(q("rPr"))
        r.insert(0, rpr)
    return rpr


def set_rpr_child(rpr, tag: str, attrs: dict[str, str]):
    """Replace (or add) child tag of a w:rPr at its schema position."""
    old = rpr.find(q(tag))
    if old is not None:
        rpr.remove(old)
    el = etree.Element(q(tag))
    for k, v in attrs.items():
        el.set(q(k), v)
    after = RPR_ORDER[RPR_ORDER.index(tag) + 1:]
    for child in rpr:
        local = etree.QName(child).localname
        if local in after:
            child.addprevious(el)
            return el
    rpr.append(el)
    return el


def shade(r, fill: str) -> None:
    set_rpr_child(ensure_rpr(r), "shd", {"val": "clear", "color": "auto", "fill": fill})
