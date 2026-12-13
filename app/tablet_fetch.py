"""« Récupérer de la tablette » (on click only): the annotated version is read from the reMarkable cloud instead of being
e-mailed back.

The cloud keeps, for a document: the PDF we sent (id.pdf), the page order (id.content, pages added on the tablet included)
and the pen strokes of each page (id/<page>.rm, reMarkable « v6 » format, read with rmscene). The strokes are drawn as
vector lines over the pages of sent.pdf (text layer and REV code kept) and pages added on the tablet become blank pages
with their strokes: the result is exactly what the tablet would e-mail, and goes through the same pipeline
(loop.process_return): page matching, ink detection, Claude, Word.

Stroke coordinates (reMarkable units, 226 dpi screen, x from the centre of the screen, y from the top) are turned into PDF
points as the tablet lays a PDF page on its screen: scaled to fit (width for a portrait letter page), top-aligned and
centred. RM_WIDTH / RM_HEIGHT (.env) let J0 correct this if the Paper Pro uses another grid.
"""
from __future__ import annotations

import io
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

log = logging.getLogger(__name__)

# colors drawn into the rebuilt PDF: the ones ink.py classifies (red = corrections, blue = comments, other = to check)
RGB = {"rouge": (0.85, 0.12, 0.12), "bleu": (0.12, 0.25, 0.85), "noir": (0.12, 0.12, 0.12), "jaune": (0.98, 0.85, 0.2)}
# rmscene PenColor values → our colors (Paper Pro palette: red and blue are their own values)
PEN_COLORS = {7: "rouge", 5: "rouge", 12: "rouge", 6: "bleu", 11: "bleu", 3: "jaune", 13: "jaune", 9: "jaune"}
HIGHLIGHTERS = {5, 18}  # rmscene Pen.HIGHLIGHTER_1 / HIGHLIGHTER_2


class FetchError(Exception):
    """French message for the window."""


@dataclass
class Stroke:
    color: str
    points: list[tuple[float, float]]
    highlighter: bool = False


@dataclass
class TabletPage:
    page_id: str
    source: int | None  # index of the page in the PDF we sent; None = page added on the tablet
    strokes: list[Stroke] = field(default_factory=list)


# ------------------------------------------------------------------------------------------------- .content / .rm
def page_order(content: dict) -> list[tuple[str, int | None]]:
    """(page id, page of the sent PDF or None) in reading order; deleted pages left out. Both .content formats."""
    cp = content.get("cPages")
    if isinstance(cp, dict) and isinstance(cp.get("pages"), list):
        out = []
        for p in cp["pages"]:
            if (p.get("deleted") or {}).get("value"):
                continue
            redir = (p.get("redir") or {}).get("value")
            out.append((p["id"], int(redir) if redir is not None and int(redir) >= 0 else None))
        return out
    pages = content.get("pages") or []
    redir = content.get("redirectionPageMap") or list(range(len(pages)))
    return [(pid, (int(redir[i]) if i < len(redir) and int(redir[i]) >= 0 else None)) for i, pid in enumerate(pages)]


def _color_of(line) -> str:
    rgba = getattr(line, "rgba", None) or getattr(line, "argb", None)
    if isinstance(rgba, int) and rgba:  # free colour of the Paper Pro: decide by hue
        r, g, b = (rgba >> 16) & 255, (rgba >> 8) & 255, rgba & 255
        if r > 150 and g < 110 and b < 110:
            return "rouge"
        if b > 140 and r < 120:
            return "bleu"
    value = getattr(getattr(line, "color", None), "value", getattr(line, "color", None))
    return PEN_COLORS.get(int(value) if isinstance(value, int) else -1, "noir")


def strokes_from_rm(data: bytes) -> list[Stroke]:
    """Pen strokes of one page (.rm v6) with rmscene; erased strokes are not in the file."""
    try:
        from rmscene import read_blocks
        from rmscene.scene_stream import SceneLineItemBlock
    except ImportError as e:
        raise FetchError("Bibliothèque rmscene absente : relancez installer.ps1") from e
    out = []
    try:
        for block in read_blocks(io.BytesIO(data)):
            if not isinstance(block, SceneLineItemBlock):
                continue
            line = getattr(block.item, "value", None)
            if line is None or not getattr(line, "points", None):
                continue
            tool = getattr(getattr(line, "tool", None), "value", getattr(line, "tool", None))
            out.append(Stroke(_color_of(line), [(float(p.x), float(p.y)) for p in line.points],
                              highlighter=tool in HIGHLIGHTERS))
    except FetchError:
        raise
    except Exception as e:  # noqa: BLE001 — unknown version of the format
        raise FetchError(f"Traits de la tablette illisibles (format reMarkable inconnu : {type(e).__name__})") from e
    return out


# ------------------------------------------------------------------------------------------------- geometry
def to_pdf_points(x: float, y: float, page_w: float, page_h: float, rm_w: float = 1404, rm_h: float = 1872,
                  dpi: float = 226) -> tuple[float, float]:
    """reMarkable units → PDF points (origin top left) for a page fitted on the screen, top-aligned, centred."""
    screen_w, screen_h = rm_w * 72 / dpi, rm_h * 72 / dpi           # screen in points
    k = max(page_w / screen_w, page_h / screen_h)                    # page points per screen point
    px = (x + rm_w / 2) * 72 / dpi * k - (screen_w * k - page_w) / 2
    py = y * 72 / dpi * k
    return px, py


def from_pdf_points(px: float, py: float, page_w: float, page_h: float, rm_w: float = 1404, rm_h: float = 1872,
                    dpi: float = 226) -> tuple[float, float]:
    """Inverse of to_pdf_points (tests, calibration)."""
    screen_w, screen_h = rm_w * 72 / dpi, rm_h * 72 / dpi
    k = max(page_w / screen_w, page_h / screen_h)
    x = (px + (screen_w * k - page_w) / 2) / k * dpi / 72 - rm_w / 2
    y = py / k * dpi / 72
    return x, y


# ------------------------------------------------------------------------------------------------- PDF
def _ops(strokes: list[Stroke], w: float, h: float, rm_w: float, rm_h: float) -> bytes:
    parts = ["q 1 J 1 j"]
    for s in strokes:
        if len(s.points) < 1:
            continue
        r, g, b = RGB[s.color]
        width = 9 if s.highlighter else 1.8
        pts = [to_pdf_points(x, y, w, h, rm_w, rm_h) for x, y in s.points]
        if len(pts) == 1:
            pts = pts * 2
        parts.append(f"{width} w {r} {g} {b} RG")
        parts.append(f"{pts[0][0]:.2f} {h - pts[0][1]:.2f} m " +
                     " ".join(f"{x:.2f} {h - y:.2f} l" for x, y in pts[1:]) + " S")
    parts.append("Q")
    return " ".join(parts).encode("latin-1")


def build_annotated_pdf(sent: Path, pages: list[TabletPage], dst: Path, rm_w: float = 1404, rm_h: float = 1872) -> None:
    """The PDF the tablet would export: pages of sent.pdf (or blank pages) with the strokes drawn over them."""
    reader = PdfReader(str(sent))
    out, scratch = PdfWriter(), PdfWriter()
    first = reader.pages[0]
    default_w, default_h = float(first.mediabox.right), float(first.mediabox.top)
    for p in pages:
        if p.source is not None and p.source < len(reader.pages):
            page = out.add_page(reader.pages[p.source])
            w, h = float(page.mediabox.right), float(page.mediabox.top)
        else:
            w, h = default_w, default_h
            page = out.add_blank_page(w, h)
        if p.strokes:
            ov = scratch.add_blank_page(w, h)
            st = DecodedStreamObject()
            st.set_data(_ops(p.strokes, w, h, rm_w, rm_h))
            ov[NameObject("/Contents")] = scratch._add_object(st)
            page.merge_page(ov)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with open(dst, "wb") as f:
        out.write(f)


# ------------------------------------------------------------------------------------------------- cloud
def read_document(sync, doc_id: str) -> tuple[list[TabletPage], str]:
    """Pages and strokes of one document of the cloud; second value = fingerprint of the annotations (no re-processing)."""
    import hashlib
    root_hash, _ = sync.root()
    live = {e[2]: e[0] for e in sync.entries(root_hash)}
    if doc_id not in live:
        raise FetchError("Document introuvable sur la tablette (supprimé ?)")
    files = sync.entries(live[doc_id], doc_id)
    by_name = {e[2]: e[0] for e in files}
    content_name = f"{doc_id}.content"
    if content_name not in by_name:
        raise FetchError("Document de la tablette incomplet (pas de .content)")
    content = json.loads(sync.get(by_name[content_name], content_name))
    fp = hashlib.sha256()
    pages = []
    for pid, source in page_order(content):
        rm_name = f"{doc_id}/{pid}.rm"
        strokes = []
        if rm_name in by_name:
            data = sync.get(by_name[rm_name], rm_name)
            fp.update(by_name[rm_name].encode())
            strokes = strokes_from_rm(data)
        pages.append(TabletPage(pid, source, strokes))
    return pages, fp.hexdigest()


def find_document(sync, visible_name: str, pdf_size: int | None = None, workers: int = 12) -> str | None:
    """Id of a document sent before ids were kept. The cloud has no search: each document must be opened. Fast path:
    the document holds our PDF byte for byte, so the documents whose total size is closest to sent.pdf are opened first
    (one request each, in parallel) and the one holding a .pdf of exactly that size wins; names only as a last resort."""
    from concurrent.futures import ThreadPoolExecutor
    root_hash, _ = sync.root()
    entries = sync.entries(root_hash)

    def holds_pdf(e) -> bool:
        try:
            return any(f[2] == f"{e[2]}.pdf" and int(f[4]) == pdf_size for f in sync.entries(e[0], e[2]))
        except Exception:  # noqa: BLE001 — one unreadable document does not stop the search
            return False

    if pdf_size:
        sized = [e for e in entries if int(e[4] or 0) >= pdf_size]
        unsized = [e for e in entries if int(e[4] or 0) == 0]
        order = sorted(sized, key=lambda e: int(e[4]) - pdf_size) + unsized
        with ThreadPoolExecutor(workers) as pool:
            for k in range(0, len(order), workers * 2):
                batch = order[k:k + workers * 2]
                hits = [e for e, ok in zip(batch, pool.map(holds_pdf, batch)) if ok]
                for e in hits:
                    if len(hits) == 1 or sync.meta(e[0], e[2]).get("visibleName") == visible_name:
                        return e[2]
    try:  # last resort: the name of every document, in parallel
        with ThreadPoolExecutor(workers) as pool:
            metas = list(pool.map(lambda e: (e[2], sync.meta(e[0], e[2])), entries))
        for eid, m in metas:
            if m.get("type") == "DocumentType" and m.get("visibleName") == visible_name and m.get("parent") != "trash":
                return eid
        return None
    finally:
        sync.save_cache()
