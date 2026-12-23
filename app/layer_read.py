"""« Calque + Claude » reading (user's request 2026-12-20): the 4th engine of the reMarkable panel.

Everything the « Script + IA » engine does stays (script_read: strikes, « // », loops, arrows, capitals, numbered labels,
same plan); two things change:
- Claude receives the WHOLE notes layer of a page (all the strokes, drawn alone on white: the printed text is never in
  the picture), the handwritten groups boxed with their ids, and what the code measured (start and end of each arrow,
  struck words). It transcribes each group with the whole layer in view (continuations, labels, capitals);
- each point the code could not settle (« À vérifier », unsure) is asked again: the layer around the point, the printed
  lines next to it (only those) and the measures → Claude gives its opinion; it is applied only when the code finds its
  words in those lines, otherwise the point stays « À vérifier ».
The document itself is never sent: only strokes, and the words of the few lines a mark touches."""
from __future__ import annotations

import logging

from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger(__name__)

LAYER_SCALE = 2.5     # pixels per point of the layer picture
LAYER_MAX_SIDE = 1600
AROUND = 36.0         # points of layer kept around a point asked again
MAX_ASKED = 10        # points asked again per page (one call)
KINDS = {"supprimer", "remplacer", "inserer"}


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


def draw_layer(inks, boxes: list[tuple[str, tuple]], clip: tuple | None = None, scale: float = LAYER_SCALE,
               pad: int = 24) -> Image.Image:
    """The strokes of the page alone (black), each box in blue with its id; clip = (x0, y0, x1, y1) in points."""
    from .script_read import _box
    if clip is None:
        clip = _box(inks)
    x0, y0, x1, y1 = clip
    w, h = int((x1 - x0) * scale) + 2 * pad, int((y1 - y0) * scale) + 2 * pad
    img = Image.new("RGB", (max(w, 64), max(h, 64)), "white")
    d = ImageDraw.Draw(img)
    to = lambda x, y: ((x - x0) * scale + pad, (y - y0) * scale + pad)  # noqa: E731
    for s in inks:
        pts = [to(x, y) for x, y in s.pts]
        if len(pts) == 1:
            pts = pts * 2
        d.line(pts, fill=(0, 0, 0), width=max(2, int(scale * 0.7)), joint="curve")
    f = _font(max(12, int(scale * 6)))
    for bid, (bx0, by0, bx1, by1) in boxes:
        a, b = to(bx0 - 2, by0 - 2), to(bx1 + 2, by1 + 2)
        d.rectangle([a, b], outline=(30, 90, 230), width=2)
        d.text((a[0], max(0, a[1] - f.size - 2) if hasattr(f, "size") else a[1] - 14), bid, fill=(30, 90, 230), font=f)
    if max(img.size) > LAYER_MAX_SIDE:
        k = LAYER_MAX_SIDE / max(img.size)
        img = img.resize((round(img.width * k), round(img.height * k)))
    return img


class LayerReader:
    """Claude as reader of the notes layer; same interface as the « script » transcriber, plus the layer and the
    second opinion (script_read uses them when `layer` is true)."""
    layer = True

    def __init__(self, client):
        self.client = client
        self.name = "Calque + " + (getattr(client, "name", "") or "Claude")

    @property
    def calls(self) -> int:
        n = getattr(self.client, "calls", 0)
        return n if isinstance(n, int) else 0

    def read_layer(self, img: Image.Image, ids: list[str], facts: list[str]) -> dict[str, tuple[str, bool, str]]:
        from .llm import prompts
        from .llm.schemas import Readings
        res = self.client._ask(prompts.LAYER_SYSTEM, prompts.layer_request(ids, facts),
                               [("calque des notes de la page (texte imprimé retiré, groupes encadrés en bleu)", img)],
                               Readings)
        return {r.id.strip(): (r.texte.strip(), r.sur, r.autre.strip()) for r in res.lectures}

    def transcribe(self, images):  # groups read alone (not used while `layer` is true; kept for the same interface)
        from .llm import prompts
        from .llm.schemas import Readings
        res = self.client._ask(prompts.TRANSCRIBE_SYSTEM, prompts.transcribe_request([i for i, _ in images]),
                               [(f"{i} : écriture seule", img) for i, img in images], Readings)
        return {r.id.strip(): (r.texte.strip(), r.sur, r.autre.strip()) for r in res.lectures}

    def read_insert_page(self, img):
        return self.client.read_insert_page(img)

    def second_opinion(self, items: list[dict]) -> dict:
        from .llm import prompts
        from .llm.schemas import Opinions
        res = self.client._ask(prompts.OPINION_SYSTEM, prompts.opinion_request(items),
                               [(f"{it['id']} : calque autour du point", it["image"]) for it in items], Opinions)
        return {o.id.strip(): o for o in res.avis}


def _describe(d: dict) -> str:
    t = d.get("type")
    if t == "inserer":
        return f"insérer « {d.get('texte', '')} » {d.get('position') or 'apres'} « {d.get('ancre', '')} »"
    if t in ("remplacer", "supprimer"):
        return f"{t} « {d.get('cible', '')} »" + (f" par « {d.get('texte', '')} »" if t == "remplacer" else "")
    return ""


def check(op, lines_by_id: dict) -> str:
    """'' when the opinion can be written: its words are in the line it names; else why it is set aside."""
    if op.type not in KINDS:
        return "opération inconnue"
    ln = lines_by_id.get(op.ligne)
    if ln is None:
        return "ligne hors du passage"
    text = ln.line.text
    from .docx_ops.tracked import find_all, whole_words

    def has(words: str) -> bool:  # whole words of the line (« la » is not in « plateau »)
        return bool(whole_words(text, words, find_all(text, words)))
    if op.type in ("supprimer", "remplacer"):
        if not op.cible.strip() or not has(op.cible):
            return "mots absents de la ligne"
        if op.type == "remplacer" and not op.texte.strip():
            return "remplacement sans texte"
    else:
        if not op.texte.strip():
            return "insertion sans texte"
        if op.ancre.strip() and not has(op.ancre):
            return "point d'insertion absent de la ligne"
        if op.position not in ("avant", "apres"):
            return "position inconnue"
    return ""


def ask_again(reader, found: list[dict], marks: list[dict], inks, lines, facts_of) -> list[dict]:
    """Points left to check or unsure, asked again with the layer around them; returns the page's operations."""
    from .script_read import _box
    todo = [k for k, d in enumerate(found)
            if (d["type"] == "a_verifier" or not d.get("sur", True)) and d.get("marques")][:MAX_ASKED]
    if not todo:
        return found
    by_mark = {m["id"]: m for m in marks}
    items, ctx = [], {}
    for n, k in enumerate(todo, 1):
        d = found[k]
        ms = [by_mark[m] for m in d["marques"] if m in by_mark]
        if not ms:
            continue
        bx0, by0 = min(m["x0"] for m in ms), min(m["y0"] for m in ms)
        bx1, by1 = max(m["x1"] for m in ms), max(m["y1"] for m in ms)
        clip = (bx0 - AROUND, by0 - AROUND, bx1 + AROUND, by1 + AROUND)
        near = [s for s in inks if s.x1 >= clip[0] and s.x0 <= clip[2] and s.y1 >= clip[1] and s.y0 <= clip[3]]
        if not near:
            continue
        cx0, cy0, cx1, cy1 = _box(near)
        clip = (min(clip[0], cx0), min(clip[1], cy0), max(clip[2], cx1), max(clip[3], cy1))
        own = [t for t in lines if t.line.y1 >= by0 - 14 and t.line.y0 <= by1 + 14]
        if d.get("ligne"):
            own += [t for t in lines if t.line.id == d["ligne"] and t not in own]
        if not own and lines:
            from .script_read import nearest_line
            own = [nearest_line(lines, ((bx0 + bx1) / 2, (by0 + by1) / 2))]
        own = sorted(own, key=lambda t: t.line.y0)[:4]
        pid = f"P{n}"
        ctx[pid] = (k, {t.line.id: t for t in own})
        items.append({"id": pid, "image": draw_layer(near, [(m["id"], (m["x0"], m["y0"], m["x1"], m["y1"])) for m in ms],
                                                     clip=clip, scale=4.0),
                      "raison": d.get("raison", ""), "lu": d.get("texte", ""), "autre": d.get("autre", ""),
                      "propose": _describe(d), "faits": facts_of(ms),
                      "lignes": [{"id": t.line.id, "text": t.line.text} for t in own]})
    if not items:
        return found
    from .llm.claude import LLMError
    try:
        got = reader.second_opinion(items)
    except LLMError as e:  # the first reading stays; the points stay « À vérifier »
        log.warning("second opinion: %s", e)
        return found
    out = list(found)
    for pid, (k, lines_by_id) in ctx.items():
        d, op = found[k], got.get(pid)
        if op is None:
            continue
        if op.decision.strip().lower() != "appliquer":
            out[k] = {**d, "raison": (d.get("raison") or "à vérifier") + " — Claude n'a pas tranché"
                                     + (f" : {op.raison}" if op.raison else "")}
            continue
        why = check(op, lines_by_id)
        if why:
            out[k] = {**d, "raison": (d.get("raison") or "à vérifier") + f" — avis de Claude écarté ({why})"}
            continue
        new = {**d, "type": op.type, "ligne": op.ligne, "cible": op.cible.strip() if op.type != "inserer" else "",
               "texte": op.texte.strip(), "ancre": op.ancre.strip() if op.type == "inserer" else "",
               "position": op.position if op.type == "inserer" else "apres", "sur": True,
               "raison": "avis de Claude" + (f" : {op.raison}" if op.raison else ""), "avis": True,
               "avant": _describe(d) or d.get("raison", "")}
        if new.get("cible") != d.get("cible") or new["ligne"] != d.get("ligne"):
            new.pop("span", None)
        if op.type != "inserer":
            new.pop("choix", None)
        out[k] = new
    return out
