"""« Script » reading of the annotations (user's request 2026-12-20): the code decides what the strokes do, the AI only
reads handwriting.

The tablet gives the strokes as vectors (rounds/<id>/strokes.json, PDF points of the sent page, calibration applied),
and the sent PDF gives the box of every printed word. So, without any model:
- strike = straight, flat stroke through the middle of a line → the words it covers (several lines of one paragraph
  struck end to end = one passage);
- « // » = two short parallel slanted strokes on a line → new paragraph before the next word;
- loop around words = passage to move (with an arrow to where it goes);
- arrow = long, fairly straight stroke: one end at the handwriting, the other end at the text (a strike: replace;
  a gap between words: insert; a loop: the passage moves there);
- what is left is handwriting, grouped by distance. Each group is drawn ALONE on white (no printed text, no arrow) and
  only that picture goes to the AI, which transcribes it. A capital letter above a word, « 1) » labels and margin blocks
  that start with the same number are paired by the code.
The plan has the same form as interpret.analyze: apply.py, the « À vérifier » list and the corrections are unchanged.
Uncertain geometry is never guessed silently: sur=false with the reason."""
from __future__ import annotations

import json
import logging
import math
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw

from . import ink
from .codes import FOOTER_RE
from .interpret import CROP_DPI, DPI, colour_rule, match_pages
from .layer_read import ask_again, draw_layer
from .pdf_ops import pagemap

log = logging.getLogger(__name__)
BATCH = 8            # handwriting pictures per AI call
DRAW_SCALE = 5.0     # pixels per point of the pictures given to the AI
NEAR_END = 10.0      # an arrow end touches something closer than this (points)
NUM_RE = re.compile(r"^\s*[(\[]?\s*(\d{1,2}|[①②③④⑤⑥⑦⑧⑨])\s*[)\].:]?\s*")
CIRCLED = "①②③④⑤⑥⑦⑧⑨"


# ------------------------------------------------------------------------------------------------- strokes
@dataclass
class Ink:
    color: str
    pts: list[tuple[float, float]]
    hl: bool = False
    id: str = ""
    x0: float = field(init=False)
    y0: float = field(init=False)
    x1: float = field(init=False)
    y1: float = field(init=False)
    length: float = field(init=False)
    chord: float = field(init=False)

    def __post_init__(self):
        xs, ys = [p[0] for p in self.pts], [p[1] for p in self.pts]
        self.x0, self.x1, self.y0, self.y1 = min(xs), max(xs), min(ys), max(ys)
        self.length = sum(math.dist(a, b) for a, b in zip(self.pts, self.pts[1:]))
        self.chord = math.dist(self.pts[0], self.pts[-1])

    @property
    def straight(self) -> float:
        return self.chord / self.length if self.length else 0.0

    @property
    def angle(self) -> float:
        """Direction of the chord, 0–180° (0 = horizontal)."""
        (ax, ay), (bx, by) = self.pts[0], self.pts[-1]
        return math.degrees(math.atan2(by - ay, bx - ax)) % 180

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2


def _box(items) -> tuple[float, float, float, float]:
    return (min(i.x0 for i in items), min(i.y0 for i in items), max(i.x1 for i in items), max(i.y1 for i in items))


def _dist_box(p: tuple[float, float], box) -> float:
    x0, y0, x1, y1 = box
    dx = max(x0 - p[0], 0, p[0] - x1)
    dy = max(y0 - p[1], 0, p[1] - y1)
    return math.hypot(dx, dy)


def _overlap(a0, a1, b0, b1) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def _inside(p, poly) -> bool:
    x, y = p
    inside = False
    for (ax, ay), (bx, by) in zip(poly, poly[1:] + poly[:1]):
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay + 1e-9) + ax:
            inside = not inside
    return inside


# ------------------------------------------------------------------------------------------------- printed words
@dataclass
class TLine:
    line: pagemap.Line
    words: list[pagemap.Word]

    @property
    def h(self) -> float:
        return max(4.0, self.line.y1 - self.line.y0)


def text_lines(sent: Path, j: int, stored: list[pagemap.Line]) -> list[TLine]:
    """The lines of pagemap.json with their word boxes (same grouping as pagemap.build, same ids)."""
    pdf = pagemap.open_pdf(sent)
    try:
        grouped = [(ln, ws) for ln, ws in pagemap.group_lines(pagemap.page_words(pdf[j]), j)
                   if not FOOTER_RE.search(ln.text)]
    finally:
        pdf.close()
    by_id = {ln.id: ln for ln in stored}
    out = []
    for k, (_, ws) in enumerate(grouped):
        ln = by_id.get(f"L{k + 1}")
        if ln is not None:
            out.append(TLine(ln, ws))
    return out


def gap_at(tl: TLine, x: float) -> tuple[str, str]:
    """Insertion point at x on a line → (ancre, position): up to three words before the gap (après), else the first
    words of the line (avant)."""
    ws = tl.words
    before = [i for i, w in enumerate(ws) if (w.x0 + w.x1) / 2 <= x]
    if not before:
        return " ".join(w.text for w in ws[:3]), "avant"
    i = before[-1]
    return " ".join(w.text for w in ws[max(0, i - 2):i + 1]), "apres"


def nearest_line(lines: list[TLine], p: tuple[float, float]) -> TLine | None:
    if not lines:
        return None
    return min(lines, key=lambda t: max(t.line.y0 - p[1], 0, p[1] - t.line.y1) + 0.001 * abs(t.line.x0 - p[0]))


# ------------------------------------------------------------------------------------------------- shapes
LEAD_SIGNS = "(«“\"'[¿¡"
TAIL_SIGNS = ".,;:!?)»”\"'…]"


@dataclass
class Strike:
    tl: TLine
    words: list[pagemap.Word]
    inks: list[Ink]
    partial: bool = False
    lines: list[TLine] = field(default_factory=list)  # several lines struck end to end

    def _trim(self) -> tuple[int, int]:
        """Signs stuck to the first / last struck word (« essentiel, », « (voir ») that the pen did not cross: left in the
        text. A word's letters are taken as equally wide."""
        if not self.inks or not self.words:
            return 0, 0
        ix0, ix1 = min(i.x0 for i in self.inks), max(i.x1 for i in self.inks)
        first, last = self.words[0], self.words[-1]
        lead = len(first.text) - len(first.text.lstrip(LEAD_SIGNS))
        tail = len(last.text) - len(last.text.rstrip(TAIL_SIGNS))
        cw_f = (first.x1 - first.x0) / max(1, len(first.text))
        cw_l = (last.x1 - last.x0) / max(1, len(last.text))
        if lead and (len(self.words) > 1 or lead < len(first.text)) and ix0 > first.x0 + 0.6 * lead * cw_f:
            lead_cut = lead
        else:
            lead_cut = 0
        if tail and (len(self.words) > 1 or tail + lead_cut < len(last.text)) and ix1 < last.x1 - 0.6 * tail * cw_l:
            tail_cut = tail
        else:
            tail_cut = 0
        return lead_cut, tail_cut

    @property
    def cible(self) -> str:
        a, b = self._trim()
        t = " ".join(w.text for w in self.words)
        return t[a:len(t) - b]

    @property
    def span(self) -> list[int] | None:
        """Characters of the struck words in the text of their line (one line only)."""
        if self.lines:
            return None
        ids = [k for k, w in enumerate(self.tl.words) if any(w is x for x in self.words)]
        if not ids:
            return None
        def off(k):
            return len(" ".join(w.text for w in self.tl.words[:k])) + (1 if k else 0)
        a, b = self._trim()
        return [off(ids[0]) + a, off(ids[-1]) + len(self.tl.words[ids[-1]].text) - b]

    @property
    def box(self):
        return (min(w.x0 for w in self.words), min(w.y0 for w in self.words),
                max(w.x1 for w in self.words), max(w.y1 for w in self.words))


def _plain(c: str) -> str:
    import unicodedata
    return "".join(x for x in unicodedata.normalize("NFD", c.lower()) if not unicodedata.combining(x))


def strike_of(s: Ink, lines: list[TLine]) -> Strike | None:
    if s.hl or s.chord < 5 or s.straight < 0.75 or 14 < s.angle < 166:
        return None
    for tl in lines:
        ln = tl.line
        if s.y1 - s.y0 > 0.8 * tl.h or not (ln.y0 + 0.12 * tl.h <= s.cy <= ln.y1 - 0.08 * tl.h):
            continue
        hit = [w for w in tl.words if _overlap(w.x0, w.x1, s.x0, s.x1) >= 0.5 * (w.x1 - w.x0)]
        if hit:
            return Strike(tl, hit, [s])
        part = [w for w in tl.words if _overlap(w.x0, w.x1, s.x0, s.x1) > 0]
        if part:
            return Strike(tl, part[:1], [s], partial=True)
    return None


def join_strikes(strikes: list[Strike], lines: list[TLine]) -> list[Strike]:
    """Strokes on the same line merge; a strike to the end of a line followed by one from the start of the next line
    of the same paragraph = one passage."""
    order = {id(t): k for k, t in enumerate(lines)}
    by_line: dict[int, Strike] = {}
    rest = []
    for st in strikes:
        if st.partial:
            rest.append(st)
            continue
        k = order[id(st.tl)]
        if k in by_line:
            cur = by_line[k]
            ids = {id(w) for w in cur.words} | {id(w) for w in st.words}
            cur.words = [w for w in st.tl.words if id(w) in ids]
            cur.inks += st.inks
        else:
            by_line[k] = st
    out: list[Strike] = []
    for k in sorted(by_line):
        st = by_line[k]
        prev = out[-1] if out else None
        if (prev and not prev.partial and order[id(prev.lines[-1] if prev.lines else prev.tl)] == k - 1
                and (prev.lines[-1] if prev.lines else prev.tl).words[-1] is prev.words[-1]
                and st.words[0] is st.tl.words[0] and st.tl.line.para == prev.tl.line.para):
            prev.lines = (prev.lines or [prev.tl]) + [st.tl]
            prev.words += st.words
            prev.inks += st.inks
            continue
        out.append(st)
    return out + rest


def slashes(inks: list[Ink], lines: list[TLine]) -> list[tuple[list[Ink], TLine, float]]:
    """« // »: two short parallel strokes slanted like / on a line."""
    cand = [s for s in inks if not s.hl and 4 <= s.chord <= 26 and s.straight > 0.8 and 35 <= (180 - s.angle) % 180 <= 85]
    out, used = [], set()
    for a in cand:
        for b in cand:
            if a is b or id(a) in used or id(b) in used:
                continue
            if abs(a.angle - b.angle) < 20 and 1 < abs(a.cx - b.cx) < 12 and abs(a.cy - b.cy) < 8:
                cy = (a.cy + b.cy) / 2  # the line whose middle is nearest (a tall « // » also touches the line above)
                near = [t for t in lines if _overlap(t.line.y0 - 4, t.line.y1 + 4, min(a.y0, b.y0), max(a.y1, b.y1)) > 0]
                tl = min(near, key=lambda t: abs((t.line.y0 + t.line.y1) / 2 - cy)) if near else None
                if tl:
                    used |= {id(a), id(b)}
                    out.append(([a, b], tl, (a.cx + b.cx) / 2))
    return out


def loop_words(s: Ink, lines: list[TLine]) -> list[tuple[TLine, list[pagemap.Word]]]:
    """A closed stroke around printed words → those words, by line."""
    if s.hl or s.length < 40 or s.chord > 0.3 * math.hypot(s.x1 - s.x0, s.y1 - s.y0) or s.x1 - s.x0 < 15:
        return []
    out = []
    for tl in lines:
        inside = [w for w in tl.words if _inside(((w.x0 + w.x1) / 2, (w.y0 + w.y1) / 2), s.pts)]
        if inside:
            out.append((tl, inside))
    return out


def is_arrow(s: Ink) -> bool:
    return not s.hl and ((s.chord >= 30 and s.straight >= 0.5) or (s.chord >= 20 and s.straight >= 0.65))


def clusters(inks: list[Ink]) -> list[list[Ink]]:
    """Handwriting: strokes closer than a letter gap (side by side) or a line gap (above / below) go together."""
    parent = list(range(len(inks)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, a in enumerate(inks):
        for k in range(i + 1, len(inks)):
            b = inks[k]
            dx = max(a.x0 - b.x1, b.x0 - a.x1, 0)
            dy = max(a.y0 - b.y1, b.y0 - a.y1, 0)
            v_overlap = _overlap(a.y0, a.y1, b.y0, b.y1) > 0.3 * min(a.y1 - a.y0 + 1, b.y1 - b.y0 + 1)
            if (dx <= 9 and (v_overlap or dy <= 2)) or (dy <= 5 and _overlap(a.x0, a.x1, b.x0, b.x1) > 0):
                parent[find(i)] = find(k)
    groups: dict[int, list[Ink]] = {}
    for i, s in enumerate(inks):
        groups.setdefault(find(i), []).append(s)
    return sorted(groups.values(), key=lambda g: (round(_box(g)[1] / 6), _box(g)[0]))


def draw(inks: list[Ink], scale: float = DRAW_SCALE, pad: int = 16) -> Image.Image:
    """The strokes alone, black on white: what the AI reads (no printed text, no arrow)."""
    x0, y0, x1, y1 = _box(inks)
    w, h = int((x1 - x0) * scale) + 2 * pad, int((y1 - y0) * scale) + 2 * pad
    img = Image.new("L", (max(w, 32), max(h, 32)), 255)
    d = ImageDraw.Draw(img)
    for s in inks:
        pts = [((x - x0) * scale + pad, (y - y0) * scale + pad) for x, y in s.pts]
        if len(pts) == 1:
            pts = pts * 2
        d.line(pts, fill=0, width=max(2, int(scale * 0.6)), joint="curve")
    if max(img.size) > 1344:
        k = 1344 / max(img.size)
        img = img.resize((round(img.width * k), round(img.height * k)))
    return img


# ------------------------------------------------------------------------------------------------- page
@dataclass
class Writing:
    id: str
    inks: list[Ink]
    text: str = ""
    sure: bool = True
    used: bool = False
    other: str = ""  # second possible reading given by the AI when it hesitates

    @property
    def box(self):
        return _box(self.inks)

    @property
    def color(self) -> str:
        cs = [s.color for s in self.inks]
        return max(set(cs), key=cs.count)

    @property
    def number(self) -> int | None:
        m = NUM_RE.match(self.text)
        if not m:
            return None
        g = m.group(1)
        return CIRCLED.index(g) + 1 if g in CIRCLED else int(g)

    @property
    def is_label(self) -> bool:
        return self.number is not None and not NUM_RE.sub("", self.text).strip()

    @property
    def body(self) -> str:
        return NUM_RE.sub("", self.text, count=1).strip() if self.number is not None else self.text.strip()


def read_page_script(reader, inks: list[Ink], lines: list[TLine], page: int, has_insert: bool) -> tuple[list[dict], list[dict]]:
    """Operations of one page (plan form, without the fields added by analyze) and the marks (for crops)."""
    edits: list[dict] = []
    marks: list[dict] = []
    left = list(inks)

    def mark(kind: str, items: list[Ink], color: str) -> str:
        mid = f"S{len(marks) + 1}"
        x0, y0, x1, y1 = _box(items)
        marks.append({"id": mid, "kind": kind, "color": color, "x0": x0, "y0": y0, "x1": x1, "y1": y1})
        return mid

    seen: dict[int, str] = {}

    def wmark(w: "Writing") -> str:  # one mark per handwritten group, however many operations name it
        if id(w) not in seen:
            seen[id(w)] = mark("ecriture", w.inks, w.color)
        return seen[id(w)]

    def take(items):
        ids = {id(s) for s in items}
        left[:] = [s for s in left if id(s) not in ids]

    def colour(items):
        cs = [s.color for s in items]
        return max(set(cs), key=cs.count)

    # 1. strikes, « // », loops: pure geometry
    strikes = []
    for s in list(left):
        st = strike_of(s, lines)
        if st:
            strikes.append(st)
    strikes = join_strikes(strikes, lines)
    for st in strikes:
        take(st.inks)
    pairs = slashes(left, lines)
    for two, tl, x in pairs:
        take(two)
        after = [w for w in tl.words if (w.x0 + w.x1) / 2 >= x]
        anchor = " ".join(w.text for w in after[:3]) if after else ""
        mid = mark("saut", two, colour(two))
        if anchor:
            edits.append({"type": "saut", "marques": [mid], "ligne": tl.line.id, "ancre": anchor, "position": "avant", "sur": True})
        else:
            edits.append({"type": "a_verifier", "marques": [mid], "ligne": tl.line.id, "raison": "« // » en fin de ligne", "sur": False})
    loops = []
    for s in list(left):
        lw = loop_words(s, lines)
        if lw:
            take([s])
            loops.append((s, lw))
    arrows = [s for s in left if is_arrow(s)]
    take(arrows)
    heads = [s for s in left if s.length <= 15 and any(min(math.dist(p, a.pts[0]), math.dist(p, a.pts[-1])) < 6
                                                       for a in arrows for p in s.pts)]
    take(heads)

    # 2. handwriting: drawn alone, read by the AI
    writings = [Writing(f"H{k + 1}", g) for k, g in enumerate(clusters([s for s in left if not s.hl]))]
    layer = getattr(reader, "layer", False)  # « Calque + Claude »: the whole notes layer, with what the code measured
    facts = page_facts(writings, strikes, pairs, loops, arrows, lines) if layer else []
    unread = ""  # an answer of the AI that could not be used: the geometry stays, its writings are « à vérifier »

    def ask(fn, *args) -> dict:
        nonlocal unread
        from .llm.claude import LLMError
        try:
            return fn(*args)
        except LLMError as e:
            if not re.search(r"inexploitable|invalide", str(e)):
                raise  # no answer at all (limit, not connected, offline): the round fails and can be run again
            log.warning("transcription de la page %s inexploitable : %s", page, e)
            unread = "lecture de l'écriture inexploitable (réponse de l'IA invalide)"
            return {}
    batches = [(writings, ask(reader.read_layer, draw_layer(inks, [(w.id, w.box) for w in writings]),
                              [w.id for w in writings], [f for _, f in facts]))] if layer and writings else \
        [(writings[k:k + BATCH], None) for k in range(0, len(writings), BATCH)]
    for part, got in batches:
        if got is None:
            got = ask(reader.transcribe, [(w.id, draw(w.inks)) for w in part])
        for w in part:
            got_w = tuple(got.get(w.id, ("", False)))
            w.text, w.sure = got_w[0], got_w[1]
            w.other = NUM_RE.sub("", got_w[2], count=1).strip() if len(got_w) > 2 and got_w[2] else ""
    for s in left:
        if s.hl:
            mid = mark("surligneur", [s], s.color)
            tl = nearest_line(lines, (s.cx, s.cy))
            edits.append({"type": "a_verifier", "marques": [mid], "ligne": tl.line.id if tl else "",
                          "cible": "", "texte": "", "raison": "surligneur", "sur": False})

    def near(w: Writing, box, d=NEAR_END) -> bool:
        x0, y0, x1, y1 = box
        a0, b0, a1, b1 = w.box
        return max(x0 - a1, a0 - x1, 0) <= d and max(y0 - b1, b0 - y1, 0) <= d

    def what_at(p) -> tuple[str, object]:
        """What an arrow end touches: a writing, a strike, a loop, else the printed text."""
        for w in writings:
            if _dist_box(p, w.box) <= NEAR_END and not w.is_label:
                return "writing", w
        for st in strikes:
            if _dist_box(p, st.box) <= NEAR_END:
                return "strike", st
        for lp in loops:
            if _dist_box(p, (lp[0].x0, lp[0].y0, lp[0].x1, lp[0].y1)) <= NEAR_END:
                return "loop", lp
        for w in writings:
            if _dist_box(p, w.box) <= NEAR_END:
                return "label", w
        return "text", p

    replaced: dict[int, Writing] = {}
    links: list[tuple[Ink, str, object, str, object]] = []
    for a in arrows:
        k0, o0 = what_at(a.pts[0])
        k1, o1 = what_at(a.pts[-1])
        if k1 == "writing" and k0 != "writing":
            k0, o0, k1, o1 = k1, o1, k0, o0
        links.append((a, k0, o0, k1, o1))

    def insert_at(p, text: str, ids: list[str], sure: bool, why: str = "", autre: str = ""):
        tl = nearest_line(lines, p)
        if tl is None:
            return
        ancre, pos = gap_at(tl, p[0])
        edits.append({"type": "inserer", "marques": ids, "ligne": tl.line.id, "ancre": ancre, "position": pos,
                      "texte": text, "sur": sure, "raison": why, "autre": autre})

    for a, k0, o0, k1, o1 in links:
        if k0 == "writing":
            w: Writing = o0
            w.used = True
            ids = [mark("fleche", [a], a.color), wmark(w)]
            if k1 == "strike":
                replaced[id(o1)] = w
                o1._arrow = ids[0]
            elif k1 == "label":
                lab: Writing = o1
                lab.used = True
                ids.append(wmark(lab))
                st = next((s for s in strikes if near(lab, s.box, 14)), None)
                if st is not None:
                    replaced[id(st)] = w
                    st._arrow = ids[0]
                else:
                    insert_at((lab.box[0], (lab.box[1] + lab.box[3]) / 2), w.body, ids, w.sure)
            elif k1 == "text":
                insert_at(o1, w.body, ids, w.sure and len(lines) > 0)
            else:
                edits.append({"type": "a_verifier", "marques": ids, "texte": w.text, "sur": False,
                              "raison": "flèche entre deux textes manuscrits"})
        elif k0 == "loop" or k1 == "loop":
            lp, other, ko = (o0, (k1, o1), k1) if k0 == "loop" else (o1, (k0, o0), k0)
            loop_ink, lw = lp
            ids = [mark("deplacement", [loop_ink, a], loop_ink.color)]
            tl0, ws0 = lw[0]
            cible = " ".join(w.text for _, ws in lw for w in ws)
            if ko == "text" and len(lw) == 1:
                dtl = nearest_line(lines, other[1])
                dancre, dpos = gap_at(dtl, other[1][0])
                edits.append({"type": "deplacer", "marques": ids, "ligne": tl0.line.id, "cible": cible,
                              "dest_ligne": dtl.line.id, "dest_ancre": dancre, "dest_position": dpos, "sur": True})
            else:
                edits.append({"type": "a_verifier", "marques": ids, "ligne": tl0.line.id, "cible": cible, "sur": False,
                              "raison": "passage entouré : destination de la flèche incertaine"})
            loops = [x for x in loops if x is not lp]
        else:
            ids = [mark("fleche", [a], a.color)]
            tl = nearest_line(lines, (a.cx, a.cy))
            edits.append({"type": "a_verifier", "marques": ids, "ligne": tl.line.id if tl else "", "sur": False,
                          "raison": "flèche sans texte manuscrit à l'un des bouts"})

    # 3. numbered labels in the text ↔ blocks starting with the same number (same page) or added pages
    blocks = {w.number: w for w in writings if w.number is not None and not w.is_label and not w.used}
    for lab in [w for w in writings if w.is_label and not w.used]:
        lab.used = True
        ids = [wmark(lab)]
        st = next((s for s in strikes if near(lab, s.box, 14) and id(s) not in replaced), None)
        blk = blocks.pop(lab.number, None)
        if blk is not None:
            blk.used = True
            ids.append(wmark(blk))
            if st is not None:
                replaced[id(st)] = blk
                st._arrow = ids[0]
            else:
                insert_at((lab.box[0], (lab.box[1] + lab.box[3]) / 2), blk.body, ids, blk.sure)
        elif has_insert:
            tl = nearest_line(lines, (lab.box[0], (lab.box[1] + lab.box[3]) / 2))
            ancre, pos = gap_at(tl, lab.box[0]) if tl else ("", "apres")
            if st is not None:  # the struck words go, the text of the added page comes in their place
                edits.append({"type": "supprimer", "marques": [mark("rature", st.inks, colour(st.inks))],
                              "ligne": st.tl.line.id, "cible": st.cible, "sur": True})
                strikes = [s for s in strikes if s is not st]
                ancre, pos = gap_at(st.tl, st.box[2])
            edits.append({"type": "renvoi", "marques": ids, "ligne": tl.line.id if tl else "", "ancre": ancre,
                          "position": pos, "numero": lab.number, "sur": lab.sure})
        else:
            tl = nearest_line(lines, (lab.box[0], lab.box[1]))
            edits.append({"type": "a_verifier", "marques": ids, "ligne": tl.line.id if tl else "", "texte": lab.text,
                          "sur": False, "raison": f"renvoi {lab.number} sans texte correspondant"})

    # 4. strikes: with the writing attached (arrow, label, or written just above / below) → replace, else delete
    for st in strikes:
        w = replaced.get(id(st))
        if w is None:
            x0, y0, x1, y1 = st.box
            h = st.tl.h
            cands = [c for c in writings if not c.used and not c.is_label
                     and _overlap(c.box[0], c.box[2], x0, x1) >= 0.3 * min(c.box[2] - c.box[0], x1 - x0)
                     and (y0 - 1.7 * h <= c.box[3] <= y0 + 0.4 * h or y1 - 0.4 * h <= c.box[1] <= y1 + 1.7 * h)]
            if cands:
                w = min(cands, key=lambda c: min(abs(c.box[3] - y0), abs(c.box[1] - y1)))
        ids = [mark("rature", st.inks, colour(st.inks))]
        if getattr(st, "_arrow", None):
            ids.append(st._arrow)
        ids = list(dict.fromkeys(ids))
        if st.partial:
            word = st.words[0]
            n = len(word.text)
            sx = [s for s in st.inks]
            a = int((min(s.x0 for s in sx) - word.x0) / max(1e-6, word.x1 - word.x0) * n + 0.5)
            b = int((max(s.x1 for s in sx) - word.x0) / max(1e-6, word.x1 - word.x0) * n + 0.5)
            a, b = max(0, min(a, n - 1)), max(a + 1, min(b, n))
            new = word.text[:a] + (w.body if w else "") + word.text[b:]
            if w:
                w.used = True
                ids.append(wmark(w))
            edits.append({"type": "remplacer", "marques": ids, "ligne": st.tl.line.id, "cible": word.text, "texte": new,
                          "sur": False, "raison": "lettres barrées dans un mot : position estimée",
                          "choix": [{"edit": {"type": "remplacer", "texte": new}},
                                    {"edit": {"type": "remplacer", "texte": w.body}} if w else
                                    {"edit": {"type": "supprimer", "texte": ""}, "label": f"Supprimer tout le mot « {word.text} »"}]})
            continue
        if w is not None:
            w.used = True
            ids.append(wmark(w))
            ids = list(dict.fromkeys(ids))
            edits.append({"type": "remplacer", "marques": ids, "ligne": st.tl.line.id, "cible": st.cible,
                          "texte": w.body, "sur": w.sure, "span": st.span, "autre": w.other,
                          "raison": "" if w.sure else "écriture peu lisible"})
        else:
            edits.append({"type": "supprimer", "marques": ids, "ligne": st.tl.line.id, "cible": st.cible, "sur": True,
                          "span": st.span})

    # 5. loops without arrow, writing left: capital above a word, insertion between lines, else to check
    for lp, lw in loops:
        tl0 = lw[0][0]
        edits.append({"type": "a_verifier", "marques": [mark("entoure", [lp], lp.color)], "ligne": tl0.line.id,
                      "cible": " ".join(w.text for _, ws in lw for w in ws), "sur": False,
                      "raison": "passage entouré sans flèche"})
    for w in writings:
        if w.used:
            continue
        ids = [wmark(w)]
        x0, y0, x1, y1 = w.box
        t = w.body
        if len(t) == 1 and t.isalpha() and t.isupper():
            cands = []  # words just below the letter, same first letter (accents ignored: « E » over « état » = « État »)
            for tl in lines:
                for pw in tl.words:
                    if (pw.x0 - 6 <= (x0 + x1) / 2 <= pw.x0 + 0.5 * (pw.x1 - pw.x0)
                            and pw.y0 - 1.6 * tl.h <= y1 <= pw.y0 + 0.5 * tl.h and _plain(pw.text[:1]) == _plain(t)):
                        cands.append((abs(pw.y0 - y1), tl, pw))
            cands.sort(key=lambda c: c[0])
            if cands:
                _, tl, pw = cands[0]
                clear = len(cands) == 1 or cands[1][0] - cands[0][0] > 0.5 * tl.h  # two lines as close: not sure
                edits.append({"type": "remplacer", "marques": ids, "ligne": tl.line.id, "cible": pw.text,
                              "texte": pw.text[:1].upper() + pw.text[1:], "sur": w.sure and clear})
                continue
        on_text = sum(_overlap(pw.x0, pw.x1, x0, x1) * _overlap(pw.y0, pw.y1, y0, y1)
                      for tl in lines for pw in tl.words)
        area = max(1.0, (x1 - x0) * (y1 - y0))
        tl = nearest_line(lines, ((x0 + x1) / 2, (y0 + y1) / 2))
        margin = not lines or x1 < min(t_.line.x0 for t_ in lines) - 4 or x0 > max(t_.line.x1 for t_ in lines) + 4
        if on_text / area > 0.35:
            edits.append({"type": "a_verifier", "marques": ids, "ligne": tl.line.id if tl else "", "texte": w.text,
                          "sur": False, "raison": "écriture ou rature par-dessus le texte imprimé"})
        elif margin and t and w.color == ink.BLUE and tl:  # blue note beside the text: a Word comment on the nearest line
            edits.append({"type": "commentaire", "marques": ids, "ligne": tl.line.id, "cible": "", "texte": t,
                          "sur": w.sure, "autre": w.other,
                          "raison": "" if w.sure else "note dans la marge peu lisible"})
        elif margin or not t:
            edits.append({"type": "a_verifier", "marques": ids, "ligne": tl.line.id if tl else "", "texte": w.text,
                          "sur": False, "raison": "note dans la marge, sans flèche" if t else (unread or "écriture illisible")})
        else:  # between two lines, no arrow: inserted where it starts (point estimated), other places offered
            caret = t[:1] in "^‸∧"
            text = t.lstrip("^‸∧ ")
            insert_at((x0, (y0 + y1) / 2), text, ids, False,
                      "insertion sans flèche : point estimé" + (" (‸)" if caret else ""), autre=w.other)
            main = edits[-1]
            above = [t_ for t_ in lines if t_.line.y1 <= (y0 + y1) / 2]
            below = [t_ for t_ in lines if t_.line.y0 >= (y0 + y1) / 2]
            near_lines = ([max(above, key=lambda t_: t_.line.y1)] if above else []) + \
                         ([min(below, key=lambda t_: t_.line.y0)] if below else [])
            choix = []
            for t_ in near_lines:
                for x in (x0, (x0 + x1) / 2):
                    ancre, pos = gap_at(t_, x)
                    if (t_.line.id, ancre, pos) != (main["ligne"], main["ancre"], main["position"]) and \
                            all((c["edit"]["ligne"], c["edit"]["ancre"], c["edit"]["position"]) != (t_.line.id, ancre, pos)
                                for c in choix):
                        choix.append({"edit": {"ligne": t_.line.id, "ancre": ancre, "position": pos}})
            main["choix"] = [{"edit": {"ligne": main["ligne"], "ancre": main["ancre"], "position": main["position"]}}] + choix[:3]
    if layer and hasattr(reader, "second_opinion"):
        def facts_of(ms):
            return [f for (fx0, fy0, fx1, fy1), f in facts
                    if any(max(fx0 - m["x1"], m["x0"] - fx1, fy0 - m["y1"], m["y0"] - fy1) <= NEAR_END for m in ms)]
        edits = ask_again(reader, edits, marks, inks, lines, facts_of)
    return edits, marks


def page_facts(writings, strikes, pairs, loops, arrows, lines) -> list[tuple[tuple, str]]:
    """What the code measured on the strokes, in words, each with the box it concerns (for the « calque » reading)."""
    out = []
    for st in strikes:
        out.append((st.box, f"rature sur « {st.cible} » ({st.tl.line.id})"))
    for two, tl, x in pairs:
        after = [w for w in tl.words if (w.x0 + w.x1) / 2 >= x]
        out.append((_box(two), f"« // » (nouveau paragraphe) avant « {' '.join(w.text for w in after[:3])} » ({tl.line.id})"))
    for lp, lw in loops:
        out.append(((lp.x0, lp.y0, lp.x1, lp.y1),
                    f"passage entouré : « {' '.join(w.text for _, ws in lw for w in ws)} » ({lw[0][0].line.id})"))

    def end(p) -> str:
        for w in writings:
            if _dist_box(p, w.box) <= NEAR_END:
                return f"l'écriture {w.id}"
        for st in strikes:
            if _dist_box(p, st.box) <= NEAR_END:
                return f"la rature de « {st.cible} »"
        for lp, lw in loops:
            if _dist_box(p, (lp.x0, lp.y0, lp.x1, lp.y1)) <= NEAR_END:
                return "le passage entouré"
        tl = nearest_line(lines, p)
        if tl is None:
            return "la marge"
        ancre, pos = gap_at(tl, p[0])
        return f"le texte, {'avant' if pos == 'avant' else 'après'} « {ancre} » ({tl.line.id})"
    for k, a in enumerate(arrows, 1):
        out.append(((a.x0, a.y0, a.x1, a.y1), f"flèche {k} : départ = {end(a.pts[0])} ; arrivée = {end(a.pts[-1])}"))
    return out


def transcribe_page(reader, inks: list[Ink]):
    """An added page: its strokes alone, read for the numbered blocks (same answer as interpret)."""
    return reader.read_insert_page(draw(inks, scale=2.0).convert("RGB"))


def load_strokes(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data.get("pages", [])


def analyze(reader, version_dir: Path, returned: Path, code: str, n: int, out_dir: Path, engine: str = "") -> dict:
    """Same output as interpret.analyze (plan.json), from strokes.json beside returned.pdf."""
    from .llm.claude import LLMError
    src = returned.parent / "strokes.json"
    if not src.exists():
        raise LLMError("Lecture par script impossible : ce retour n'a pas les traits de la tablette (reçu par courriel ?). "
                       "Choisissez Claude ou Local, puis « Relancer »")
    out_dir.mkdir(parents=True, exist_ok=True)
    tablet = load_strokes(src)
    pages = pagemap.load(version_dir / "pagemap.json")
    sent = version_dir / "sent.pdf"
    assign = match_pages(returned, sent, code, n)
    plan: dict = {"code": code, "version": n, "assign": assign, "edits": [], "inserts": {}, "marks": 0, "pages": [],
                  "engine": engine or ("calque" if getattr(reader, "layer", False) else "script")}
    for i, j in enumerate(assign):
        if j is None or j >= len(pages) or i >= len(tablet):
            continue
        inks = [Ink(s["color"], [tuple(p) for p in s["pts"]], s.get("hl", False)) for s in tablet[i]["strokes"] if s["pts"]]
        if not inks:
            continue
        info = pages[j]
        lines = text_lines(sent, j, info.lines)
        has_insert = i + 1 < len(assign) and assign[i + 1] is None
        found, marks = read_page_script(reader, inks, lines, j, has_insert)
        if not marks:
            continue
        a_hi = pagemap.render(returned, i, CROP_DPI)
        a = pagemap.render(returned, i, DPI)
        mks = [ink.Mark(m["id"], m["color"], m["x0"], m["y0"], m["x1"], m["y1"], 0) for m in marks]
        ink.overlay(a, mks, DPI).save(out_dir / f"p{j + 1}-page.png")
        color_of = {m["id"]: m["color"] for m in marks}
        mdicts = []
        for m, mk in zip(marks, mks):
            name = f"p{j + 1}-{m['id']}.png"
            ink.crop(a_hi, mk, CROP_DPI).save(out_dir / name)
            mdicts.append({**m, "crop": name})
        plan["marks"] += len(marks)
        plan["pages"].append({"page": j, "returned_index": i, "marks": mdicts})
        by_id = {t.line.id: t.line for t in lines}
        for d in found:
            d = {"cible": "", "texte": "", "ancre": "", "raison": "", "position": None, "dest_ligne": "", "dest_ancre": "",
                 "dest_position": "apres", "numero": None, "barres": [], "ajouts": [], **d, "page": j}
            if d["position"] is None:
                d["position"] = "avant" if d["type"] == "saut" else "apres"
            d = colour_rule(d, color_of)
            ln = by_id.get(d.get("ligne") or "")
            d["line"] = asdict(ln) if ln else None
            span = d.pop("span", None)
            if (span and ln and ln.start is not None and d["cible"]
                    and ln.text.lower().count(d["cible"].lower()) > 1):  # « La » and « la » on one line: the struck one
                d["line"] = {**d["line"], "start": ln.start + span[0], "end": ln.start + span[1]}
            dl = by_id.get(d.get("dest_ligne") or "")
            d["dest_line"] = asdict(dl) if dl else None
            for c in d.get("choix") or []:
                cl = by_id.get(c["edit"].get("ligne") or "")
                if cl is not None:
                    c["edit"]["line"] = asdict(cl)
            first = next((m for m in marks if m["id"] in d["marques"]), None)
            d["x0"], d["y0"] = (first["x0"], first["y0"]) if first else (0.0, ln.y0 if ln else 0.0)
            d["crops"] = [md["crop"] for md in mdicts if md["id"] in d["marques"]]
            plan["edits"].append(d)
    after = None
    for i, j in enumerate(assign):
        if j is not None:
            after = j
            continue
        if i >= len(tablet):
            continue
        inks = [Ink(s["color"], [tuple(p) for p in s["pts"]]) for s in tablet[i]["strokes"] if s["pts"] and not s.get("hl")]
        if not inks:
            continue
        img = pagemap.render(returned, i, CROP_DPI)
        name = f"ajout-{i + 1}.png"
        img.save(out_dir / name)
        res = transcribe_page(reader, inks)
        for r in res.renvois:
            plan["inserts"][str(r.numero)] = {"texte": r.texte, "sur": r.sur, "image": name}
        if res.texte_sans_numero.strip():
            ln = pages[after].lines[-1] if after is not None and pages[after].lines else None
            plan["edits"].append({"type": "a_verifier", "marques": [], "ligne": ln.id if ln else "", "cible": "",
                                  "texte": res.texte_sans_numero, "raison": "texte sans numéro sur une page ajoutée",
                                  "sur": False, "page": after if after is not None else 0,
                                  "line": asdict(ln) if ln else None, "dest_line": None, "crops": [name]})
    plan["insert_pages"] = sum(1 for j in assign if j is None)
    (out_dir / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    return plan


def save_strokes(pages, sent: Path, dst: Path, rm_w: float, rm_h: float, calib: dict | None) -> None:
    """At fetch time: the strokes of every tablet page in PDF points of its page (calibration applied)."""
    from pypdf import PdfReader

    from . import tablet_fetch as tf
    reader = PdfReader(str(sent))
    first = reader.pages[0]
    dw, dh = float(first.mediabox.right), float(first.mediabox.top)
    out = []
    for p in pages:
        if p.source is not None and p.source < len(reader.pages):
            mb = reader.pages[p.source].mediabox
            w, h = float(mb.right), float(mb.top)
        else:
            w, h = dw, dh
        to_pt = tf.mapper(w, h, rm_w, rm_h, calib)
        out.append({"source": p.source, "w": w, "h": h,
                    "strokes": [{"color": s.color, "hl": s.highlighter,
                                 "pts": [[round(v, 2) for v in to_pt(x, y)] for x, y in s.points]} for s in p.strokes]})
    dst.write_text(json.dumps({"pages": out}), encoding="utf-8")

