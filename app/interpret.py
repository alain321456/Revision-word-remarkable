"""Returned PDF → plan of operations (plan.json). Ink detection is deterministic; Claude reads the marks; nothing is written
to the Word file here (that is apply.py, which may have to wait until the file is closed in Word).

Page matching: every page we sent carries « REV-code vN pK/T » in its text layer; a page without it is a page added on the
tablet (insertion page). If the tablet's export has no text layer at all, pages are matched by image similarity instead.
"""
from __future__ import annotations

import json
import re
import logging
from dataclasses import asdict
from pathlib import Path

import numpy as np

from . import ink
from .codes import parse_footer
from .llm import prompts
from .llm.claude import ClaudeClient
from .pdf_ops import pagemap

log = logging.getLogger(__name__)
DPI = 150
CROP_DPI = 200
GROUP = 10  # marks per Claude call (each call still sees the whole page)…
GROUP_MAX = 18  # …but neighbouring marks (strike + arrow + handwriting) stay in the same call up to this number
NEAR_PT = 14.0  # two marks closer than this are read together


def _thumb(img) -> np.ndarray:
    g = np.asarray(img.convert("L").resize((120, int(120 * img.height / img.width))), dtype=np.float32)
    return (g - g.mean()) / (g.std() + 1e-6)


def match_pages(returned: Path, sent: Path, code: str, n: int) -> list[int | None]:
    """For each page of the returned PDF: index of the page we sent, or None for a page added on the tablet."""
    ret = pagemap.open_pdf(returned)
    try:
        count = len(ret)
        found = []
        for i in range(count):
            f = parse_footer(pagemap.page_text(ret[i]))
            found.append(f[2] - 1 if f and f[0] == code else None)
    finally:
        ret.close()
    if any(x is not None for x in found):
        return found
    # no text layer: image similarity, in order
    orig = pagemap.open_pdf(sent)
    try:
        sent_count = len(orig)
    finally:
        orig.close()
    o_th = [_thumb(pagemap.render(sent, j, 30)) for j in range(sent_count)]
    out, j0 = [], 0
    for i in range(count):
        t = _thumb(pagemap.render(returned, i, 30))
        best, score = None, 0.0
        for j in range(j0, sent_count):
            o = o_th[j]
            h = min(len(o), len(t))
            c = float((o[:h] * t[:h]).mean())
            if c > score:
                best, score = j, c
        if best is not None and score > 0.6:
            out.append(best)
            j0 = best + 1
        else:
            out.append(None)
    return out


SPECK_PT = 7.0  # a mark smaller than this (both sides) is a speck…


def drop_specks(marks: list[ink.Mark], lines: list[pagemap.Line]) -> list[ink.Mark]:
    """Tiny marks left in the margins (bits not erased, a touch of the pen) are ignored; a tiny mark ON or right beside
    a line of text is kept: it may be an accent, a comma, a dot. Marks renumbered M1, M2…"""
    def near_text(m: ink.Mark) -> bool:
        cx, cy = (m.x0 + m.x1) / 2, (m.y0 + m.y1) / 2
        return any(ln.x0 - 6 <= cx <= ln.x1 + 6 and ln.y0 - 8 <= cy <= ln.y1 + 8 for ln in lines)
    kept = [m for m in marks if max(m.x1 - m.x0, m.y1 - m.y0) >= SPECK_PT or near_text(m)]
    for i, m in enumerate(kept, 1):
        m.id = f"M{i}"
    if len(kept) < len(marks):
        log.info("%d petite(s) marque(s) hors du texte ignorée(s) (restes d'effacement)", len(marks) - len(kept))
    return kept


def _gap(a: ink.Mark, b: ink.Mark) -> float:
    """Distance between the boxes of two marks (0 when they overlap)."""
    dx = max(a.x0 - b.x1, b.x0 - a.x1, 0.0)
    dy = max(a.y0 - b.y1, b.y0 - a.y1, 0.0)
    return (dx * dx + dy * dy) ** 0.5


def _clusters(marks: list[ink.Mark], near: float) -> list[list[ink.Mark]]:
    """Sets of marks linked by neighbours closer than `near`, in reading order."""
    left, out = list(marks), []
    while left:
        cluster, todo = [], [left.pop(0)]
        while todo:
            m = todo.pop()
            cluster.append(m)
            close = [x for x in left if _gap(m, x) <= near]
            left = [x for x in left if x not in close]
            todo += close
        out.append(sorted(cluster, key=marks.index))
    return out


def group_marks(marks: list[ink.Mark], size: int = GROUP, limit: int = GROUP_MAX) -> list[list[list[ink.Mark]]]:
    """Calls to make: each is a list of clusters (marks read together). A mark is never separated from its neighbours,
    unless a whole chain of them is too long for one call: the chain is then cut where the marks are furthest apart."""
    def cut(cluster: list[ink.Mark], near: float) -> list[list[ink.Mark]]:
        if len(cluster) <= limit:
            return [cluster]
        if near < 1:  # marks all touching: cut in reading order
            return [cluster[k:k + limit] for k in range(0, len(cluster), limit)]
        return [c for part in _clusters(cluster, near * 0.6) for c in cut(part, near * 0.6)]
    clusters = [c for part in _clusters(marks, NEAR_PT) for c in cut(part, NEAR_PT)]
    clusters.sort(key=lambda c: marks.index(c[0]))
    calls: list[list[list[ink.Mark]]] = []
    for c in clusters:
        if calls and sum(map(len, calls[-1])) + len(c) <= size:
            calls[-1].append(c)
        else:
            calls.append([c])
    return calls


CORRECTION_COLORS = {ink.RED, ink.BLACK}


def colour_rule(d: dict, color_of: dict[str, str]) -> dict:
    """The colour decides, not the model: red and black are never a comment, blue is never a correction, another colour
    is always checked by the user. color_of = colour of every mark of the page."""
    def check(why: str) -> dict:
        d.update(type="a_verifier", sur=False, raison=why + (f" ({d['raison']})" if d.get("raison") else ""))
        return d
    if d["type"] == "a_verifier":
        return d
    colors = {color_of[x] for x in d["marques"]}
    if not colors:
        return check("opération sans marque reconnue")
    if colors - CORRECTION_COLORS - {ink.BLUE}:
        return check("couleur hors du code")
    if d["type"] == "commentaire":
        if ink.BLUE not in colors:
            return check("note rouge ou noire : correction à préciser")
        d["marques"] = [x for x in d["marques"] if color_of[x] == ink.BLUE]  # a red mark must have its own correction
    elif colors == {ink.BLUE}:
        if not (d.get("texte", "").strip() and d["type"] in ("inserer", "remplacer")):
            return check("marque bleue : commentaire sans texte lisible")
        d.update(type="commentaire", cible=d.get("cible") or d.get("ancre", ""))
    elif ink.BLUE in colors:
        return check("bleu (commentaire) et rouge ou noir (correction) mêlés")
    return d


def merge_calls(edits: list[dict]) -> list[dict]:
    """One change read by two calls (a mark next to those of another call) must be applied once. Each edit has « call »;
    the reading of the call that had the most of its marks to treat is kept."""
    def text(e: dict) -> str:
        return " ".join(re.findall(r"\w+", e.get("texte", "").lower()))

    def clean(s: str) -> str:
        return s.strip(" .,;").lower()

    def same_change(a: dict, b: dict) -> bool:
        if a["call"] == b["call"] or a["page"] != b["page"] or not set(a["marques"]) & set(b["marques"]):
            return False
        if a["type"] == b["type"] == "supprimer":
            return a.get("ligne") == b.get("ligne") and a["cible"].strip(" .,;") == b["cible"].strip(" .,;")
        if a["type"] == b["type"] == "saut":
            return True
        if a["type"] == b["type"] == "renvoi":
            return a.get("numero") == b.get("numero")
        if a["type"] == b["type"] == "deplacer":
            return a["cible"].strip(" .,;") == b["cible"].strip(" .,;")
        if a["type"] == b["type"] and a["type"] in ("inserer", "commentaire"):
            return True  # the same handwriting read twice (« très bien » / « bien »): written once
        kinds = {a["type"], b["type"]}
        return bool(text(a)) and text(a) == text(b) and (len(kinds) == 1 or kinds == {"inserer", "remplacer"})
    out: list[dict] = []
    for e in edits:
        twin = next((x for x in out if same_change(e, x)), None)
        if twin is None:
            out.append(e)
            continue
        # a reading that also strikes words is never dropped for one that does not, even if it is less certain
        best = max((twin, e), key=lambda x: (x["type"] == "remplacer", x["sur"], x["own"]))
        other = e if best is twin else twin
        if best["type"] == other["type"] == "remplacer":
            a, b = clean(best["cible"]), clean(other["cible"])
            if a in b:
                best = other
            elif b not in a:
                best.update(sur=False, raison=f"deux lectures du passage remplacé : « {best['cible']} » ou « {other['cible']} »")
        elif best["type"] == "deplacer" and any(clean(best.get(k) or "") != clean(other.get(k) or "")
                                                for k in ("dest_ligne", "dest_ancre", "dest_position")):
            best.update(sur=False, raison=f"deux lectures de la destination : « {best.get('dest_ancre')} » ou "
                                          f"« {other.get('dest_ancre')} »")
        elif best["type"] == other["type"] and best["type"] in ("inserer", "commentaire") and text(best) != text(other):
            if text(best) and text(other) and (text(other) in text(best) or text(best) in text(other)):
                best = max((best, other), key=lambda x: len(text(x)))  # « bien » inside « très bien »: the whole one
            else:
                best.update(sur=False, raison=f"deux lectures du texte : « {best.get('texte', '')} » ou « {other.get('texte', '')} »")
        best["marques"] = list(dict.fromkeys(twin["marques"] + e["marques"]))
        out[next(i for i, x in enumerate(out) if x is twin)] = best
    sure = [e for e in out if e["type"] != "a_verifier" and e["sur"]]

    def already_read(e: dict) -> bool:  # « part of a text read in another call »: nothing left to check
        return (e["type"] == "a_verifier" and bool(text(e)) and bool(e["marques"])
                and any(x["call"] != e["call"] and set(e["marques"]) <= set(x["marques"]) and text(e) in text(x) for x in sure))
    return drop_contained([e for e in out if not already_read(e)])


def drop_contained(edits: list[dict]) -> list[dict]:
    """Two calls may read the same strike, one of them only in part (« the » → 2) and « the other with » → 2)): the
    complete reading is kept, otherwise the short one would be applied to another « the » of the line."""
    def words(s: str) -> str:
        return " " + " ".join(re.findall(r"\w+", s.lower())) + " "

    def part_of(a: dict, b: dict) -> bool:
        wa, wb = words(a.get("cible", "")), words(b.get("cible", ""))
        return (a["type"] in ("supprimer", "remplacer") and b["type"] in ("supprimer", "remplacer")
                and a["page"] == b["page"] and a.get("ligne") == b.get("ligne") and bool(set(a["marques"]) & set(b["marques"]))
                and bool(wa.strip()) and wa != wb and wa in wb
                and a.get("texte", "").strip() in ("", b.get("texte", "").strip()))
    out = []
    for a in edits:
        whole = next((b for b in edits if b is not a and part_of(a, b)), None)
        if whole is None:
            out.append(a)
        else:
            while (bigger := next((b for b in edits if b is not whole and part_of(whole, b)), None)) is not None:
                whole = bigger  # the one that is kept in the end
            whole["marques"] += [x for x in a["marques"] if x not in whole["marques"]]
    return out


def _touched(m: ink.Mark, lines: list[pagemap.Line]) -> list[str]:
    hit = [ln.id for ln in lines if ln.y1 >= m.y0 - 3 and ln.y0 <= m.y1 + 3]
    if hit:
        return hit
    if not lines:
        return []
    mid = (m.y0 + m.y1) / 2
    near = min(lines, key=lambda ln: abs((ln.y0 + ln.y1) / 2 - mid))
    return [near.id]


def analyze(claude: ClaudeClient, version_dir: Path, returned: Path, code: str, n: int, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    pages = pagemap.load(version_dir / "pagemap.json")
    sent = version_dir / "sent.pdf"
    assign = match_pages(returned, sent, code, n)
    plan: dict = {"code": code, "version": n, "assign": assign, "edits": [], "inserts": {}, "marks": 0, "pages": []}
    for i, j in enumerate(assign):
        if j is None or j >= len(pages):
            continue
        o, a = pagemap.render(sent, j, DPI), pagemap.render(returned, i, DPI)
        info = pages[j]
        marks = drop_specks(ink.detect(o, a, DPI), info.lines)
        if not marks:
            continue
        lines = info.lines
        by_id = {ln.id: ln for ln in lines}
        plan["marks"] += len(marks)
        a_hi = pagemap.render(returned, i, CROP_DPI)
        mark_dicts = []
        for m in marks:
            crop_name = f"p{j + 1}-{m.id}.png"
            ink.crop(a_hi, m, CROP_DPI).save(out_dir / crop_name)
            mark_dicts.append({**asdict(m), "lines": _touched(m, lines), "crop": crop_name})
        ink.overlay(a, marks, DPI).save(out_dir / f"p{j + 1}-page.png")
        plan["pages"].append({"page": j, "returned_index": i, "marks": mark_dicts})
        has_insert = i + 1 < len(assign) and assign[i + 1] is None
        line_dicts = [{"id": ln.id, "para": ln.para, "text": ln.text} for ln in lines]
        overlay_img = ink.overlay(a_hi, marks, CROP_DPI)
        covered: set[str] = set()
        color_of = {m.id: m.color for m in marks}
        found: list[dict] = []
        for call, clusters in enumerate(group_marks(marks)):
            group = [m for c in clusters for m in c]
            crops = []
            for c in clusters:
                if len(c) > 1:  # the marks of a change seen together: where an arrow starts and where it leads
                    box = ink.Mark("", "", min(m.x0 for m in c), min(m.y0 for m in c), max(m.x1 for m in c),
                                   max(m.y1 for m in c), 0)
                    crops.append((", ".join(m.id for m in c), prompts.ZONE, ink.crop(a_hi, box, CROP_DPI)))
                crops += [(m.id, m.color, ink.crop(a_hi, m, CROP_DPI)) for m in c]
            res = claude.read_page(overlay_img, crops, line_dicts, mark_dicts, [m.id for m in group], has_insert)
            for e in res.edits:
                d = e.model_dump()
                d["page"] = j
                d["marques"] = [x for x in d["marques"] if x in color_of]
                d = colour_rule(d, color_of)
                covered.update(d["marques"])
                d["call"], d["own"] = call, sum(m.id in d["marques"] for m in group)
                first = next((md for md in mark_dicts if md["id"] in d["marques"]), None)
                if d["ligne"] not in by_id and first and first["lines"]:
                    d["ligne"] = first["lines"][0]
                ln = by_id.get(d["ligne"])
                d["line"] = asdict(ln) if ln else None
                dl = by_id.get(d.get("dest_ligne") or "")
                d["dest_line"] = asdict(dl) if dl else None
                d["x0"], d["y0"] = (first["x0"], first["y0"]) if first else (0.0, ln.y0 if ln else 0.0)
                found.append(d)
        for d in merge_calls(found):
            d["crops"] = [md["crop"] for md in mark_dicts if md["id"] in d["marques"]]
            del d["call"], d["own"]
            plan["edits"].append(d)
        for md in mark_dicts:  # every mark is accounted for: forgotten ones are checked by the user
            if md["id"] not in covered:
                ln = by_id.get(md["lines"][0]) if md["lines"] else None
                plan["edits"].append({"type": "a_verifier", "marques": [md["id"]], "ligne": ln.id if ln else "",
                                      "cible": "", "texte": "", "raison": f"marque {md['color']} non interprétée",
                                      "sur": False, "page": j, "line": asdict(ln) if ln else None,
                                      "dest_line": None, "crops": [md["crop"]], "x0": md["x0"], "y0": md["y0"]})
    after = None
    for i, j in enumerate(assign):
        if j is not None:
            after = j
            continue
        img = pagemap.render(returned, i, CROP_DPI)
        if np.asarray(img.convert("L")).min() > 200:  # blank page
            continue
        name = f"ajout-{i + 1}.png"
        img.save(out_dir / name)
        res = claude.read_insert_page(img)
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
