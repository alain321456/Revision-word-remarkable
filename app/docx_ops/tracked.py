"""Tracked changes (w:ins / w:del) and comments written straight into the Word XML.

Every change made by the agent during one round carries the same author and the same date (Revisions.author/date): the
display copy uses them to shade exactly this round's changes. The user's own pending tracked changes are left as they are.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from docx.text.paragraph import Paragraph
from docx.text.run import Run
from lxml import etree

from .textmodel import model, preserve, q, runs_in_range, split_at

REV_TAGS = ("ins", "del", "moveFrom", "moveTo", "rPrChange", "pPrChange")


@dataclass
class Revisions:
    author: str
    date: str = field(default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    next_id: int = 1

    @classmethod
    def for_document(cls, doc, author: str, date: str | None = None) -> "Revisions":
        ids = [int(v) for tag in REV_TAGS for el in doc.element.body.iter(q(tag))
               if (v := el.get(q("id"))) and v.lstrip("-").isdigit()]
        r = cls(author=author, next_id=max(ids, default=0) + 1)
        if date:
            r.date = date
        return r

    def mark(self, tag: str):
        el = etree.Element(q(tag))
        el.set(q("id"), str(self.next_id))
        el.set(q("author"), self.author)
        el.set(q("date"), self.date)
        self.next_id += 1
        return el

    def is_mine(self, el) -> bool:
        return el.get(q("author")) == self.author and el.get(q("date")) == self.date


# ---------------------------------------------------------------------------------------------------------- searching
_CHARMAP = {"’": "'", "‘": "'", "ʼ": "'", "«": '"', "»": '"', "“": '"', "”": '"', " ": " ", " ": " ",
            " ": " ", "–": "-", "—": "-", "‑": "-", "\t": " ", "\n": " ", "\r": " "}


def normalize(s: str) -> tuple[str, list[int]]:
    """Lower case, typographic quotes/dashes/spaces unified, runs of spaces collapsed; idx[i] = offset in s of out[i]."""
    out, idx = [], []
    for i, ch in enumerate(s):
        c = _CHARMAP.get(ch, ch).lower()
        if len(c) != 1:
            c = ch
        if c == " " and out and out[-1] == " ":
            continue
        out.append(c)
        idx.append(i)
    return "".join(out), idx


def find_all(text: str, needle: str) -> list[tuple[int, int]]:
    """Every occurrence of needle in text (normalized comparison), as [start, end) offsets in text."""
    nt, idx = normalize(text)
    nn, _ = normalize(needle.strip())
    if not nn:
        return []
    out, start = [], 0
    while (k := nt.find(nn, start)) >= 0:
        a = idx[k]
        b = idx[k + len(nn) - 1] + 1
        out.append((a, b))
        start = k + 1
    return out


def locate(text: str, needle: str, window: tuple[int, int] | None = None) -> tuple[int, int] | None:
    """The single occurrence of needle: first inside window (the line where the mark is), else in the whole paragraph."""
    hits = find_all(text, needle)
    if window:
        lo, hi = window
        inside = [h for h in hits if h[0] >= lo - 2 and h[1] <= hi + 2]
        if len(inside) == 1:
            return inside[0]
        near = [h for h in hits if h[1] > lo - 2 and h[0] < hi + 2]  # crosses the line edges
        if len(near) == 1:
            return near[0]
    return hits[0] if len(hits) == 1 else None


# ---------------------------------------------------------------------------------------------------------- changes
def _climb_out_of_revision(r, rev: Revisions):
    """Element after/before which a new w:ins can be placed: never nested in another w:ins. A w:ins container is split so
    that the run r ends it."""
    parent = r.getparent()
    if parent.tag not in (q("ins"), q("moveTo")):
        return r
    following = list(r.itersiblings())
    if following:
        tail = rev.mark(etree.QName(parent).localname)
        for attr in ("author", "date"):
            tail.set(q(attr), parent.get(q(attr), ""))
        for el in following:
            tail.append(el)
        parent.addnext(tail)
    return parent


def _climb_before(r, rev: Revisions):
    parent = r.getparent()
    if parent.tag not in (q("ins"), q("moveTo")):
        return r
    preceding = list(r.itersiblings(preceding=True))
    if preceding:
        head = rev.mark(etree.QName(parent).localname)
        for attr in ("author", "date"):
            head.set(q(attr), parent.get(q(attr), ""))
        for el in reversed(preceding):
            head.append(el)
        parent.addprevious(head)
    return parent


def _text_run(text: str, ref_run) -> etree._Element:
    r = etree.Element(q("r"))
    if ref_run is not None and (rpr := ref_run.find(q("rPr"))) is not None:
        import copy
        new_rpr = copy.deepcopy(rpr)
        for bad in new_rpr.findall(q("rPrChange")):
            new_rpr.remove(bad)
        r.append(new_rpr)
    for i, part in enumerate(text.split("\n")):
        if i:
            etree.SubElement(r, q("br"))
        if part:
            t = etree.SubElement(r, q("t"))
            t.text = part
            preserve(t)
    return r


def _spaced(text: str, before: str, after: str) -> str:
    """Add the spaces a handwritten insertion leaves out: « très|rapide » + « bien » → « très bien rapide »."""
    t = text.strip(" ")
    if not t:
        return t
    if before and not before.isspace() and t[0].isalnum() and before not in "'’(«\"-/":
        t = " " + t
    if after and t[-1].isalnum() and (after.isalnum() or after in "(«"):
        t = t + " "
    return t


def insert(p, pos: int, text: str, rev: Revisions, spacing: bool = True) -> list:
    """Tracked insertion of text at offset pos of paragraph p. Returns the new runs."""
    m = model(p)
    pos = max(0, min(pos, len(m.text)))
    if spacing:
        text = _spaced(text, m.text[pos - 1] if pos > 0 else "", m.text[pos] if pos < len(m.text) else "")
    if not text:
        return []
    split_at(p, pos)
    m = model(p)
    prev = next((s.run for s in reversed(m.segs) if s.end == pos and s.end > s.start), None)
    nxt = next((s.run for s in m.segs if s.start == pos and s.end > s.start), None)
    ins = rev.mark("ins")
    new_run = _text_run(text, prev if prev is not None else nxt)
    ins.append(new_run)
    if prev is not None:
        _climb_out_of_revision(prev, rev).addnext(ins)
    elif nxt is not None:
        _climb_before(nxt, rev).addprevious(ins)
    else:
        ppr = p.find(q("pPr"))
        if ppr is not None:
            ppr.addnext(ins)
        else:
            p.insert(0, ins)
    return [new_run]


def _widen_for_spaces(text: str, a: int, b: int) -> tuple[int, int]:
    """Deleting a whole word also deletes one of the spaces around it."""
    before = text[a - 1] if a > 0 else ""
    after = text[b] if b < len(text) else ""
    if after == " " and (before in ("", " ") or before.isspace()):
        return a, b + 1
    if before == " " and (after == "" or not after.isalnum()):
        return a - 1, b
    return a, b


def delete(p, a: int, b: int, rev: Revisions, tidy_spaces: bool = True) -> list:
    """Tracked deletion of [a, b) in paragraph p. Text the agent inserted during this same round is simply removed."""
    text = model(p).text
    if tidy_spaces:
        a, b = _widen_for_spaces(text, a, b)
    out = []
    for r in runs_in_range(p, a, b):
        parent = r.getparent()
        if parent.tag == q("ins") and rev.is_mine(parent):
            parent.remove(r)
            if not len(parent):
                parent.getparent().remove(parent)
            continue
        d = rev.mark("del")
        r.addprevious(d)
        d.append(r)
        for t in r.findall(q("t")):
            t.tag = q("delText")
        for t in r.findall(q("instrText")):
            t.tag = q("delInstrText")
        out.append(r)
    return out


def replace(p, a: int, b: int, text: str, rev: Revisions) -> list:
    """Deletion of [a, b) followed by the insertion of text at the same place (Word's own order: del then ins)."""
    deleted = delete(p, a, b, rev, tidy_spaces=False)
    text = text.strip()
    if not text:
        return []
    if not deleted:  # only this round's own insertion was removed: plain insertion
        return insert(p, a, text, rev, spacing=False)
    ins = rev.mark("ins")
    new_run = _text_run(text, deleted[-1])
    ins.append(new_run)
    deleted[-1].getparent().addnext(ins)
    return [new_run]


def comment(doc, p, a: int, b: int, text: str, author: str, initials: str = "") -> bool:
    """Word comment on [a, b) of paragraph p (a point is widened to the word around it). False if nothing to anchor on."""
    m = model(p)
    if not m.text.strip():
        return False
    if b <= a:  # widen a point to the surrounding word
        a = b = max(0, min(a, len(m.text) - 1))
        while a > 0 and not m.text[a - 1].isspace():
            a -= 1
        while b < len(m.text) and not m.text[b].isspace():
            b += 1
        if b <= a:
            a, b = 0, len(m.text)
    runs = runs_in_range(p, a, b)
    if not runs:
        return False
    para = Paragraph(p, doc._body)
    doc.add_comment([Run(runs[0], para), Run(runs[-1], para)], text=text, author=author, initials=initials or author[:2])
    return True


WORD_RE = re.compile(r"\w+", re.UNICODE)
