"""Returned PDF → plan of operations (plan.json). Ink detection is deterministic; Claude reads the marks; nothing is written
to the Word file here (that is apply.py, which may have to wait until the file is closed in Word).

Page matching: every page we sent carries « REV-code vN pK/T » in its text layer; a page without it is a page added on the
tablet (insertion page). If the tablet's export has no text layer at all, pages are matched by image similarity instead.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict
from pathlib import Path

import numpy as np

from . import ink
from .codes import parse_footer
from .llm.claude import ClaudeClient
from .pdf_ops import pagemap

log = logging.getLogger(__name__)
DPI = 150
CROP_DPI = 200
GROUP = 10  # marks per Claude call (each call still sees the whole page)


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
        marks = ink.detect(o, a, DPI)
        if not marks:
            continue
        info = pages[j]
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
        for g in range(0, len(marks), GROUP):
            group = marks[g:g + GROUP]
            crops = [(m.id, m.color, ink.crop(a_hi, m, CROP_DPI)) for m in group]
            res = claude.read_page(overlay_img, crops, line_dicts, mark_dicts, [m.id for m in group], has_insert)
            for e in res.edits:
                d = e.model_dump()
                d["page"] = j
                covered.update(d["marques"])
                first = next((md for md in mark_dicts if md["id"] in d["marques"]), None)
                if d["ligne"] not in by_id and first and first["lines"]:
                    d["ligne"] = first["lines"][0]
                ln = by_id.get(d["ligne"])
                d["line"] = asdict(ln) if ln else None
                dl = by_id.get(d.get("dest_ligne") or "")
                d["dest_line"] = asdict(dl) if dl else None
                d["crops"] = [md["crop"] for md in mark_dicts if md["id"] in d["marques"]]
                d["x0"], d["y0"] = (first["x0"], first["y0"]) if first else (0.0, ln.y0 if ln else 0.0)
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
