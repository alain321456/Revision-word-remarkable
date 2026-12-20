"""s01 — annotated PDF → one image per annotated paragraph + manifest.json (pure Python, no AI). docs/pipeline_vlm.md §3.

Reuses the pipeline of the app: interpret.match_pages (pages sent ↔ pages returned, added pages), ink.detect (marks,
color), the page map (lines ↔ paragraph + character span). A slice = one paragraph on one page with all the marks
attached to it: its lines, the marks, and margins around them, rendered at 200 dpi with a thin green frame (ink.GUIDE,
never a pen color) around the target paragraph. Paragraphs without ink are not in the manifest (no AI time spent).

Mark → paragraph: the paragraph of the lines the mark overlaps vertically (most overlap wins); a mark in the margin
goes to the paragraph of the nearest line. A mark that overlaps lines of several paragraphs is attached to the main one
and flagged `far` (long arrow, move: s03 turns it into « À vérifier » unless the VLM explains it). A mark near no
paragraph line (header, footer, blank area) is an orphan.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw

from .. import ink
from ..interpret import match_pages
from ..pdf_ops import pagemap
from .contracts import InsertPage, Manifest, OrphanMark, Slice, SliceLine, SliceMark

log = logging.getLogger(__name__)
DETECT_DPI = 150      # same as interpret.DPI: thresholds of ink.py were set at this resolution
NEAR_PT = 36          # a margin mark farther than this from every paragraph line is an orphan
FRAME_PAD_PT = 2.5


def parse_version_dir(version_dir: Path) -> tuple[str, int]:
    """data/versions/<code>/v<n> → (code, n)."""
    name = version_dir.name
    if not (name.startswith("v") and name[1:].isdigit()):
        raise ValueError(f"dossier de version inattendu : {version_dir} (attendu …/<code>/v<n>)")
    return version_dir.parent.name, int(name[1:])


def latest_return(version_dir: Path) -> Path | None:
    """returned.pdf of the most recent round of a version (retour-<id>, highest id)."""
    rounds = [d for d in version_dir.glob("retour-*") if (d / "returned.pdf").exists()]
    rounds.sort(key=lambda d: int(d.name.split("-", 1)[1]) if d.name.split("-", 1)[1].isdigit() else -1)
    return rounds[-1] / "returned.pdf" if rounds else None


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def attach(mark: ink.Mark, lines: list[pagemap.Line]) -> tuple[int | None, bool]:
    """(paragraph of the mark, touches several paragraphs) — lines outside the text (para None) are ignored."""
    text_lines = [ln for ln in lines if ln.para is not None]
    if not text_lines:
        return None, False
    score: dict[int, float] = {}
    for ln in text_lines:
        ov = _overlap(mark.y0, mark.y1, ln.y0 - 1, ln.y1 + 1)
        if ov > 0:
            score[ln.para] = score.get(ln.para, 0.0) + ov
    if score:
        para = max(score, key=lambda k: (score[k], -k))
        return para, len(score) > 1
    mid = (mark.y0 + mark.y1) / 2
    near = min(text_lines, key=lambda ln: min(abs(ln.y0 - mid), abs(ln.y1 - mid)))
    if min(abs(near.y0 - mark.y1), abs(mark.y0 - near.y1), abs(near.y0 - mid)) > NEAR_PT:
        return None, False
    return near.para, False


def _union(boxes: list[tuple[float, float, float, float]]) -> tuple[float, float, float, float]:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _grow(box, margin: float, w: float, h: float) -> tuple[float, float, float, float]:
    return (max(0.0, box[0] - margin), max(0.0, box[1] - margin), min(w, box[2] + margin), min(h, box[3] + margin))


def render_slice(page_img: Image.Image, dpi: int, box, target_box) -> Image.Image:
    """Crop `box` (points) of the annotated page, green frame around `target_box`."""
    s = dpi / 72
    img = page_img.crop((int(box[0] * s), int(box[1] * s), int(round(box[2] * s)), int(round(box[3] * s)))).copy()
    d = ImageDraw.Draw(img)
    fx0, fy0 = (target_box[0] - box[0] - FRAME_PAD_PT) * s, (target_box[1] - box[1] - FRAME_PAD_PT) * s
    fx1, fy1 = (target_box[2] - box[0] + FRAME_PAD_PT) * s, (target_box[3] - box[1] + FRAME_PAD_PT) * s
    d.rectangle((max(0, fx0), max(0, fy0), min(img.width - 1, fx1), min(img.height - 1, fy1)),
                outline=ink.GUIDE, width=max(1, dpi // 100))
    return img


def extract(version_dir: Path, returned_pdf: Path, docx_name: str, run_dir: Path, dpi: int = 200,
            margin_pt: float = 28) -> Manifest:
    """Write run_dir/manifest.json and run_dir/slices/*.png; paragraphs without ink are left out."""
    code, n = parse_version_dir(version_dir)
    pages = pagemap.load(version_dir / "pagemap.json")
    paras: list[str] = json.loads((version_dir / "paras.json").read_text(encoding="utf-8"))
    sent = version_dir / "sent.pdf"
    slices_dir = run_dir / "slices"
    slices_dir.mkdir(parents=True, exist_ok=True)
    assign = match_pages(returned_pdf, sent, code, n)
    man = Manifest(document=docx_name, source_pdf=str(returned_pdf), version_dir=str(version_dir), code=code, version=n,
                   dpi=dpi, margin_pt=margin_pt, created=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   pages=len(assign))
    after = None
    for i, j in enumerate(assign):
        if j is None:  # page added on the tablet
            img = pagemap.render(returned_pdf, i, dpi)
            if min(img.convert("L").getextrema()) > 200:  # blank
                continue
            name = f"slices/ajout-{i + 1}.png"
            img.save(run_dir / name)
            man.insert_pages.append(InsertPage(returned_index=i, after_page=after, image=name))
            continue
        after = j
        if j >= len(pages):
            continue
        marks = ink.detect(pagemap.render(sent, j, DETECT_DPI), pagemap.render(returned_pdf, i, DETECT_DPI), DETECT_DPI)
        if not marks:
            continue
        man.marks += len(marks)
        info = pages[j]
        by_para: dict[int, list[SliceMark]] = {}
        page_img = pagemap.render(returned_pdf, i, dpi)
        for m in marks:
            para, far = attach(m, info.lines)
            sm = SliceMark(id=m.id, color=m.color, box=m.box(), far=far)
            if para is None:
                name = f"slices/p{j + 1}-{m.id}.png"
                ink.crop(page_img, m, dpi, margin_pt).save(run_dir / name)
                man.orphans.append(OrphanMark(page=j, mark=sm, image=name))
                continue
            by_para.setdefault(para, []).append(sm)
        for para in sorted(by_para):
            plines = [ln for ln in info.lines if ln.para == para]
            target = _union([(ln.x0, ln.y0, ln.x1, ln.y1) for ln in plines])
            box = _grow(_union([target] + [mk.box for mk in by_para[para]]), margin_pt, info.width, info.height)
            sid = f"p{j + 1}-P{para}"
            name = f"slices/{sid}.png"
            render_slice(page_img, dpi, box, target).save(run_dir / name)
            man.slices.append(Slice(
                id=sid, page=j, para=para, text=paras[para],
                lines=[SliceLine(id=ln.id, start=ln.start or 0, end=ln.end or 0, y0=ln.y0, y1=ln.y1) for ln in plines],
                box=box, target_box=target, marks=by_para[para], image=name))
    (run_dir / "manifest.json").write_text(man.model_dump_json(indent=1), encoding="utf-8")
    log.info("s01 : %d tranches, %d marques hors texte, %d pages ajoutées", len(man.slices), len(man.orphans),
             len(man.insert_pages))
    return man
