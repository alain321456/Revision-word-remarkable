"""Tracked changes (w:ins / w:del) and comments written straight into the Word XML.

Every change made by the agent during one round carries the same author and the same date (Revisions.author/date): the
display copy uses them to shade exactly this round's changes. The user's own pending tracked changes are left as they are.
"""
from __future__ import annotations

import copy
import difflib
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


def find_words(text: str, needle: str) -> list[tuple[int, int]]:
    """Occurrences of the same words in the same order, whatever is between them (« low exposure » = « low-exposure »):
    for a passage of at least 3 words copied by the AI with a hyphen or a comma changed. The punctuation at both ends is
    in the span only if the needle has it."""
    want = [normalize(w)[0] for w in WORD_RE.findall(needle)]
    if len(want) < 3:
        return []
    toks = [(m.start(), m.end(), normalize(m.group())[0]) for m in WORD_RE.finditer(text)]
    words = list(WORD_RE.finditer(needle))
    head = normalize(needle[:words[0].start()].strip())[0]
    tail = normalize(needle[words[-1].end():].strip())[0]
    out = []
    for i in range(len(toks) - len(want) + 1):
        if [t[2] for t in toks[i:i + len(want)]] == want:
            a, b = toks[i][0], toks[i + len(want) - 1][1]
            for ch in tail:
                if normalize(text[b:b + 1])[0] != ch:
                    break
                b += 1
            for ch in reversed(head):
                if a == 0 or normalize(text[a - 1])[0] != ch:
                    break
                a -= 1
            out.append((a, b))
    return out


def whole_words(text: str, needle: str, hits: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Only the hits that start and end on word edges: « la » is never found inside « plateau », « eau rou » never cuts
    two words. A needle starting or ending with a sign (« , ») needs no edge on that side."""
    n = needle.strip()
    if not n:
        return hits
    a_word, b_word = n[0].isalnum(), n[-1].isalnum()
    return [(a, b) for a, b in hits
            if not (a_word and a > 0 and text[a - 1].isalnum()) and not (b_word and b < len(text) and text[b].isalnum())]


def locate(text: str, needle: str, window: tuple[int, int] | None = None) -> tuple[int, int] | None:
    """The single occurrence of needle: first inside window (the line where the mark is), else in the whole paragraph."""
    hits = whole_words(text, needle, find_all(text, needle) or find_words(text, needle))
    if window:
        lo, hi = window
        inside = [h for h in hits if h[0] >= lo - 2 and h[1] <= hi + 2]
        if len(inside) == 1:
            return inside[0]
        near = [h for h in hits if h[1] > lo - 2 and h[0] < hi + 2]  # crosses the line edges
        if len(near) == 1:
            return near[0]
        reach = max(120, int(1.5 * (hi - lo)))  # elsewhere: only on the lines next to the mark, never far away
        hits = [h for h in hits if h[1] > lo - reach and h[0] < hi + reach]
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


CITATION_RE = re.compile(r"ADDIN\s+(ZOTERO|EN\.CITE|CSL_CITATION|Mendeley)|\bCITATION\b", re.I)


def fields(p) -> list[tuple[list, str]]:
    """Complex fields of paragraph p (outermost only, begin and end in p): (their runs from begin to end, instruction)."""
    out, depth, cur, instr = [], 0, [], []
    for r in p.iter(q("r")):
        fc = r.find(q("fldChar"))
        kind = fc.get(q("fldCharType")) if fc is not None else ""
        if kind == "begin":
            depth += 1
            if depth == 1:
                cur, instr = [], []
        if depth:
            cur.append(r)
            instr += [t.text or "" for t in r.iter(q("instrText"), q("delInstrText"))]
        if kind == "end" and depth:
            depth -= 1
            if not depth:
                out.append((cur, "".join(instr)))
    return out


def _field_with(p, r):
    """The field whose result holds run r (r itself is neither its begin nor its end), else None."""
    for runs, instr in fields(p):
        if any(x is r for x in runs[1:-1]):
            return runs, instr
    return None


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
    in_field = _field_with(p, prev) if prev is not None else None
    if in_field is not None:  # never inside a field result (Zotero, EndNote…): Word rewrites it at the next update
        _climb_out_of_revision(in_field[0][-1], rev).addnext(ins)
    elif prev is not None:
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
    runs = runs_in_range(p, a, b)
    for f_runs, instr in fields(p):  # a struck citation goes as a whole field (begin, code, result, end)
        if CITATION_RE.search(instr) and any(any(x is r for x in f_runs) for r in runs):
            runs = [r for r in runs if not any(x is r for x in f_runs)] + \
                [r for r in f_runs if r.getparent() is not None and r.getparent().tag != q("del")]
    seen_ids = set()
    unique = []
    for r in runs:
        if id(r) not in seen_ids:
            seen_ids.add(id(r))
            unique.append(r)
    for r in unique:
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


TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)+|\w+|\s+|[^\w\s]", re.UNICODE)  # « 0,05 » is one word


SOFT_SIGNS = set(".,;:-'\"")  # may follow the words around them; any other sign (%, <, parenthesis…) counts like a word


def _same(t: str) -> str:
    return " " if t.isspace() else _CHARMAP.get(t, t)


def _token_ops(old: list[str], new: list[str]):
    return difflib.SequenceMatcher(None, [_same(t) for t in old], [_same(t) for t in new], autojunk=False).get_opcodes()


def keep_original_signs(old_text: str, new_text: str, struck: str = "", added: str = "") -> str:
    """new_text (copied by the AI) with the author's own punctuation, spaces and capitals where only they differ: a
    hyphen or a comma badly copied is not a correction. What the author struck or wrote by hand is left as it is."""
    old, new = TOKEN_RE.findall(old_text), TOKEN_RE.findall(new_text)
    signs = lambda s: {c for c in s if not c.isalnum() and not c.isspace()}  # noqa: E731
    word = lambda t: t[0].isalnum() or t[0] == "_"  # noqa: E731
    written = set(WORD_RE.findall(added))
    out = []
    for tag, i1, i2, j1, j2 in _token_ops(old, new):
        was, now = old[i1:i2], new[j1:j2]
        if tag != "equal" and not any(map(word, was + now)):
            soft = all(_CHARMAP.get(c, c) in SOFT_SIGNS for c in signs("".join(was + now)))
            if soft and not (signs("".join(was)) & signs(struck) or signs("".join(now)) & signs(added)):
                now = was
        elif tag == "replace" and len(was) == len(now) and [t.lower() for t in was] == [t.lower() for t in now]:
            if not any(t in written for t in now):
                now = was
        elif tag == "equal":
            now = was
        out += now
    return "".join(out)


def _moved_pieces(new: list[str], deleted: list[tuple[str, object]]) -> list[tuple[str, object]]:
    """Inserted tokens cut into (text, run): the run of the deleted words they come from (a moved word keeps its italic,
    bold…), None for new text. `deleted` = (token, run), None between two separate passages."""
    out, k = [], 0
    while k < len(new):
        best, at = 0, 0
        for i in range(len(deleted)):
            n = 0
            while (k + n < len(new) and i + n < len(deleted) and deleted[i + n] is not None
                   and _same(deleted[i + n][0]) == _same(new[k + n])):
                n += 1
            if n > best and any(t[0].isalnum() for t in new[k:k + n]):
                best, at = n, i
        for n in range(best or 1):
            run = deleted[at + n][1] if best else None
            if out and out[-1][1] is run:
                out[-1] = (out[-1][0] + new[k + n], run)
            else:
                out.append((new[k + n], run))
        k += best or 1
    return out


def rewrite(p, a: int, b: int, text: str, rev: Revisions) -> bool:
    """[a, b) becomes text with the fewest tracked changes: the words that stay in place are not touched, the words that
    move keep their formatting. False if nothing differs."""
    old, new = TOKEN_RE.findall(model(p).text[a:b]), TOKEN_RE.findall(text)
    starts, pos = [], a
    for t in old:
        starts.append(pos)
        pos += len(t)
    starts.append(pos)
    ops = [o for o in _token_ops(old, new) if o[0] != "equal"]
    segs = [(s.start, s.end, copy.deepcopy(s.run)) for s in model(p).segs if s.end > s.start]
    deleted: list = []
    for _, i1, i2, _, _ in ops:
        deleted += [(old[i], next((r for s, e, r in segs if s <= starts[i] < e), None)) for i in range(i1, i2)] + [None]
    for _, i1, i2, j1, j2 in reversed(ops):  # from the end: the offsets before stay valid
        s, e = starts[i1], starts[i2]
        if e > s:
            delete(p, s, e, rev, tidy_spaces=False)
        for piece, run in reversed(_moved_pieces(new[j1:j2], deleted)):
            made = insert(p, s, piece, rev, spacing=False)
            if made and run is not None:
                made[0].getparent().replace(made[0], _text_run(piece, run))
    return bool(ops)


def pieces_of(p, a: int, b: int) -> list[tuple[str, object]]:
    """[a, b) of paragraph p as (text, copy of its run): taken before a move deletes it, so the text keeps its format."""
    m = model(p)
    out = []
    for sg in m.segs:
        lo, hi = max(sg.start, a), min(sg.end, b)
        if hi > lo:
            out.append((m.text[lo:hi], copy.deepcopy(sg.run)))
    return out


def insert_pieces(p, pos: int, pieces: list[tuple[str, object]], rev: Revisions) -> list:
    """Tracked insertion of text pieces, each with the format of its run (a moved passage keeps its italic, bold…)."""
    pieces = [(t, r) for t, r in pieces if t]
    if not pieces:
        return []
    m = model(p)
    pos = max(0, min(pos, len(m.text)))
    full = "".join(t for t, _ in pieces)
    spaced = _spaced(full, m.text[pos - 1] if pos > 0 else "", m.text[pos] if pos < len(m.text) else "")
    if not spaced:
        return []
    pieces[0] = (pieces[0][0].lstrip(" "), pieces[0][1])
    pieces[-1] = (pieces[-1][0].rstrip(" "), pieces[-1][1])
    if spaced.startswith(" "):
        pieces.insert(0, (" ", None))
    if spaced.endswith(" ") and not spaced.isspace():
        pieces.append((" ", None))
    made = []
    for piece, run in reversed([x for x in pieces if x[0]]):
        new = insert(p, pos, piece, rev, spacing=False)
        if new and run is not None:
            styled = _text_run(piece, run)
            new[0].getparent().replace(new[0], styled)
            new = [styled]
        made = new + made
    return made


def run_at(p, pos: int):
    """The run that begins at offset pos (split if needed): a mark that later changes elsewhere in p do not move."""
    split_at(p, pos)
    return next(s.run for s in model(p).segs if s.start == pos and s.end > s.start)


def split_paragraph(run, rev: Revisions) -> bool:
    """Tracked new paragraph before `run`: the paragraph is cut there and the first part gets an inserted paragraph mark
    (rejecting the change in Word joins the two parts again)."""
    top = run
    while top.getparent() is not None and top.getparent().tag != q("p"):
        parent = top.getparent()
        if top.getprevious() is not None:  # cut the container (w:ins, w:del, hyperlink…) in two
            head = etree.Element(parent.tag, dict(parent.attrib))
            if parent.tag in (q("ins"), q("del"), q("moveFrom"), q("moveTo")):
                head.set(q("id"), str(rev.next_id))
                rev.next_id += 1
            for el in reversed(list(top.itersiblings(preceding=True))):
                head.append(el)
            parent.addprevious(head)
        top = parent
    p = top.getparent()
    if p is None:  # the text was removed meanwhile
        return False
    second = etree.Element(q("p"))
    ppr = p.find(q("pPr"))
    if ppr is not None:  # the original paragraph mark (its section, its tracked changes) now ends the second part
        second.append(copy.deepcopy(ppr))
        for tag in ("sectPr", "pPrChange"):
            for el in ppr.findall(q(tag)):
                ppr.remove(el)
        for el in second.find(q("pPr")).findall(q("pageBreakBefore")):  # the page break stays before the first part only
            el.getparent().remove(el)
    else:
        ppr = etree.Element(q("pPr"))
        p.insert(0, ppr)
    for el in [top, *top.itersiblings()]:
        second.append(el)
    p.addnext(second)
    rpr = ppr.find(q("rPr"))
    if rpr is None:
        rpr = etree.Element(q("rPr"))
        ppr.append(rpr)  # sectPr and pPrChange, the only ones after it, were removed above
    for tag in ("ins", "del", "moveFrom", "moveTo", "rPrChange"):
        for el in rpr.findall(q(tag)):
            rpr.remove(el)
    for el in ppr.iter(q("ins"), q("del")):  # e.g. a tracked list number: never twice the same id
        el.set(q("id"), str(rev.next_id))
        rev.next_id += 1
    rpr.insert(0, rev.mark("ins"))
    return True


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
