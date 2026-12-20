"""s03 — raw_<model>.json → clean_<model>.json + plan_<model>.json (pure Python, deterministic). §3 s03_postprocess.

Small local models drift: a word of the printed text slightly misspelled, a sigle misread, two operations on the same
words, an operation the ink does not support. Each operation is checked here, BEFORE the Word file:
1. lexicon on the handwritten text (`exact` replacements, then words close to a `terms` entry);
2. target / anchor found in the paragraph: exact (tracked.find_all, normalized), several hits → the one under the ink
   (line heights of the manifest), none → closest group of words (difflib ≥ fuzzy_min, clearly better than the next);
   the document's own text then replaces the model's;
3. consistency: confidence ≥ min_confidence, text present, a correction needs red/black ink in the paragraph, a comment
   needs blue ink; flag_arrow / uncertain / rejected / unreadable answer are kept as warnings;
4. conflicts: two operations that change overlapping text (or insert inside it) in one paragraph → both warnings;
5. a slice with ink and no operation, a long mark never flagged, orphan marks, added pages → warnings.
Nothing is dropped: every warning becomes a « ⚠ À vérifier » comment (D7). The plan has the format of apply.py.
"""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path

from ..docx_ops.tracked import find_all, normalize
from .contracts import PLAN_TYPE, CleanOp, CleanPrediction, Manifest, ModelsConfig, RawPrediction, Slice, VlmOp
from .s02_infer import model_file_name

CORRECTION_COLORS = {"rouge", "noir"}
EDITS = {"delete", "replace"}
INSERTS = {"insert_before", "insert_after"}
PUNCT = ".,;:!?…»«\"'()[]"
DEFAULT_REASON = {"flag_arrow": "flèche longue, déplacement ou renvoi : à faire à la main",
                  "uncertain": "lecture incertaine"}


# ------------------------------------------------------------------------------------------------------- lexicon
def apply_lexicon(text: str, lexicon: dict, fuzzy_min: float) -> tuple[str, list[str]]:
    """Handwritten text → text with the user's terms; returns the list of changes « a → b »."""
    changes: list[str] = []
    for wrong, right in (lexicon.get("exact") or {}).items():
        if wrong.startswith("_"):
            continue
        new = re.sub(rf"(?<!\w){re.escape(wrong)}(?!\w)", right, text)
        if new != text:
            changes.append(f"{wrong} → {right}")
            text = new
    terms = [t for t in (lexicon.get("terms") or []) if " " not in t]
    if not terms:
        return text, changes
    known = {t.lower() for t in terms}

    def fix(m: re.Match) -> str:
        word = m.group()
        if len(word) < 4 or word.lower() in known:
            return word
        best = max(terms, key=lambda t: difflib.SequenceMatcher(None, word.lower(), t.lower()).ratio())
        if difflib.SequenceMatcher(None, word.lower(), best.lower()).ratio() >= fuzzy_min:
            changes.append(f"{word} → {best}")
            return best
        return word
    return re.sub(r"\w+", fix, text), changes


# ------------------------------------------------------------------------------------------------------- anchors
def _ink_spans(s: Slice, colors: set[str] | None) -> list[tuple[int, int]]:
    """Character spans of the lines that the slice's ink (of these colors) overlaps vertically."""
    out = []
    for m in s.marks:
        if colors and m.color not in colors:
            continue
        for ln in s.lines:
            if ln.y1 > ln.y0 and ln.y1 >= m.box[1] - 2 and ln.y0 <= m.box[3] + 2:
                out.append((ln.start, ln.end))
    return out


def _under_ink(hits: list[tuple[int, int]], spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    return [h for h in hits if any(h[0] < b + 2 and h[1] > a - 2 for a, b in spans)]


def _trim(text: str, a: int, b: int, needle: str) -> tuple[int, int]:
    """Drop punctuation the model did not write at the edges of a fuzzy match (« myélinisé. » for « myélinisé »)."""
    n = needle.strip()
    while b > a and text[b - 1] in PUNCT and not (n and n[-1] in PUNCT):
        b -= 1
    while a < b and text[a] in PUNCT and not (n and n[0] in PUNCT):
        a += 1
    return a, b


def _fuzzy(text: str, needle: str, fuzzy_min: float) -> list[tuple[float, tuple[int, int]]]:
    """Groups of words of text close to needle, best first: (ratio, span)."""
    toks = list(re.finditer(r"\S+", text))
    k = len(needle.split())
    if not toks or not k:
        return []
    target = normalize(needle.strip())[0]
    found = []
    for n in {max(1, k - 1), k, k + 1}:
        for i in range(len(toks) - n + 1):
            a, b = toks[i].start(), toks[i + n - 1].end()
            r = difflib.SequenceMatcher(None, normalize(text[a:b])[0].strip(PUNCT), target.strip(PUNCT)).ratio()
            if r >= fuzzy_min:
                found.append((r, _trim(text, a, b, needle)))
    found.sort(key=lambda x: -x[0])
    return found


def resolve(s: Slice, needle: str, fuzzy_min: float, colors: set[str] | None) -> tuple[tuple[int, int] | None, str]:
    """Span of needle in the paragraph, or (None, French reason)."""
    if not needle.strip():
        return None, "texte visé manquant"
    hits = find_all(s.text, needle)
    if len(hits) == 1:
        return hits[0], ""
    if len(hits) > 1:
        under = _under_ink(hits, _ink_spans(s, colors))
        if len(under) == 1:
            return under[0], ""
        return None, f"« {needle[:40]} » apparaît {len(hits)} fois dans le paragraphe"
    cands = _fuzzy(s.text, needle, fuzzy_min)
    if not cands:
        return None, f"« {needle[:40]} » introuvable dans le paragraphe"
    best_r = cands[0][0]
    top = []
    for r, span in cands:  # distinct candidates close to the best one
        if best_r - r <= 0.03 and not any(span[0] < t[1] and span[1] > t[0] for t in top):
            top.append(span)
    if len(top) > 1:
        top = _under_ink(top, _ink_spans(s, colors))
    if len(top) == 1:
        return top[0], ""
    return None, f"« {needle[:40]} » : plusieurs passages proches dans le paragraphe"


# ------------------------------------------------------------------------------------------------------- main
def _warn(op: CleanOp, reason: str) -> None:
    if op.status == "ok":
        op.status, op.reason = "warning", reason
    elif reason not in op.reason:
        op.reason += " ; " + reason


def clean_op(s: Slice, op: VlmOp, lexicon: dict, cfg: ModelsConfig) -> CleanOp:
    c = CleanOp(**op.model_dump(), slice_id=s.id, para=s.para)
    if c.text:
        c.text, c.changes = apply_lexicon(c.text, lexicon, cfg.fuzzy_min)
    colors = {m.color for m in s.marks}
    if c.op in ("flag_arrow", "uncertain"):
        _warn(c, c.note or DEFAULT_REASON[c.op])
        return c
    if c.confidence < cfg.min_confidence:
        _warn(c, f"lecture incertaine (confiance {c.confidence:.2f})")
    if c.op in EDITS | INSERTS and not colors & CORRECTION_COLORS:
        _warn(c, "correction sans encre rouge ou noire dans ce paragraphe")
    if c.op == "comment" and "bleu" not in colors:
        _warn(c, "commentaire sans encre bleue dans ce paragraphe")
    if c.op in ("replace", "comment") or c.op in INSERTS:
        if not c.text.strip():
            _warn(c, "texte manuscrit illisible ou absent")
    needle = c.anchor if c.op in INSERTS else c.target
    if c.op == "comment" and not needle.strip():
        return c  # comment on the whole paragraph
    span, why = resolve(s, needle, cfg.fuzzy_min, CORRECTION_COLORS if c.op != "comment" else {"bleu"})
    if span is None:
        _warn(c, why)
        return c
    c.span = span
    doc_text = s.text[span[0]:span[1]]
    if normalize(doc_text)[0] != normalize(needle.strip())[0]:
        c.changes.append(f"texte visé pris dans le document : « {needle.strip()} » → « {doc_text} »")
    if c.op in INSERTS:
        c.anchor = doc_text
    else:
        c.target = doc_text
    return c


def _conflicts(ops: list[CleanOp]) -> None:
    by_para: dict[int, list[CleanOp]] = {}
    for o in ops:
        if o.status == "ok" and o.span and o.op != "comment":
            by_para.setdefault(o.para, []).append(o)
    for group in by_para.values():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if _clash(a, b):
                    _warn(a, "conflit avec une autre correction du même passage")
                    _warn(b, "conflit avec une autre correction du même passage")


def _point(o: CleanOp) -> int:
    return o.span[1] if o.op == "insert_after" else o.span[0]


def _clash(a: CleanOp, b: CleanOp) -> bool:
    if a.op in EDITS and b.op in EDITS:
        return a.span[0] < b.span[1] and b.span[0] < a.span[1]
    if a.op in INSERTS and b.op in INSERTS:
        return _point(a) == _point(b)
    e, i = (a, b) if a.op in EDITS else (b, a)
    return e.span[0] < _point(i) < e.span[1]


def postprocess(manifest: Manifest, raw: RawPrediction, lexicon: dict, cfg: ModelsConfig) -> CleanPrediction:
    slices = {s.id: s for s in manifest.slices}
    ops: list[CleanOp] = []
    seen: set[str] = set()
    for rs in raw.slices:
        s = slices.get(rs.slice_id)
        if s is None:
            continue
        seen.add(s.id)
        base = {"slice_id": s.id, "para": s.para, "status": "warning"}
        if rs.answer is None:
            ops.append(CleanOp(op="uncertain", reason=f"réponse du modèle inexploitable ({rs.error or 'vide'})", **base))
            continue
        mine = [clean_op(s, op, lexicon, cfg) for op in rs.answer.ops]
        for rej in rs.rejected:
            ops.append(CleanOp(op="uncertain", text=json.dumps(rej.get("op"), ensure_ascii=False)[:300],
                               reason=f"opération hors format ({rej.get('reason', '')[:120]})", **base))
        if not mine and not rs.rejected and s.marks:
            ops.append(CleanOp(op="uncertain", reason="marque(s) " + ", ".join(m.id for m in s.marks) +
                               " non interprétée(s)", **base))
        far = [m.id for m in s.marks if m.far]
        if far and not any(o.op == "flag_arrow" for o in mine):
            ops.append(CleanOp(op="flag_arrow", reason=f"marque {', '.join(far)} vers un autre paragraphe", **base))
        ops.extend(mine)
    for s in manifest.slices:  # the model never answered (run stopped)
        if s.id not in seen:
            ops.append(CleanOp(op="uncertain", slice_id=s.id, para=s.para, status="warning",
                               reason="paragraphe annoté non lu par le modèle"))
    _conflicts(ops)
    return CleanPrediction(model=raw.model, prompt_sha256=raw.prompt_sha256, ops=ops)


# ------------------------------------------------------------------------------------------------------- plan
def to_plan(manifest: Manifest, clean: CleanPrediction) -> dict:
    """plan.json understood by apply.apply_plan; sorted there from the end of the document backwards (y0 = paragraph,
    x0 = character offset), so an operation never shifts the text of the ones still to do."""
    slices = {s.id: s for s in manifest.slices}
    edits = []
    for o in clean.ops:
        s = slices[o.slice_id]
        span = o.span or (0, len(s.text))
        e = {"type": PLAN_TYPE.get(o.op, "a_verifier"), "marques": [m.id for m in s.marks], "cible": o.target,
             "texte": o.text, "ancre": o.anchor, "position": "avant" if o.op == "insert_before" else "apres",
             "sur": o.status == "ok", "raison": o.reason, "page": s.page, "crops": [s.image],
             "line": {"id": s.id, "page": s.page, "para": s.para, "start": span[0], "end": span[1]},
             "dest_line": None, "y0": float(s.para * 4), "x0": float(_point(o) if o.span and o.op in INSERTS else span[0])}
        if e["type"] == "a_verifier" and not e["raison"]:
            e["raison"] = DEFAULT_REASON.get(o.op, "à vérifier")
        edits.append(e)
    for orphan in manifest.orphans:
        edits.append({"type": "a_verifier", "marques": [orphan.mark.id], "cible": "", "texte": "", "sur": False,
                      "raison": f"marque {orphan.mark.color} hors du texte (en-tête, pied de page ou zone vide)",
                      "page": orphan.page, "crops": [orphan.image], "line": None, "dest_line": None, "y0": 0.0, "x0": 0.0})
    for ip in manifest.insert_pages:
        edits.append({"type": "a_verifier", "marques": [], "cible": "", "texte": "", "sur": False,
                      "raison": "page ajoutée sur la tablette (renvois) : à transcrire à la main",
                      "page": ip.after_page or 0, "crops": [ip.image], "line": None, "dest_line": None,
                      "y0": 0.0, "x0": 0.0})
    return {"code": manifest.code, "version": manifest.version, "model": clean.model, "edits": edits, "inserts": {},
            "marks": manifest.marks, "insert_pages": len(manifest.insert_pages)}


def clean_path(run_dir: Path, model: str) -> Path:
    return run_dir / "predictions" / f"clean_{model_file_name(model)}.json"


def plan_path(run_dir: Path, model: str) -> Path:
    return run_dir / "predictions" / f"plan_{model_file_name(model)}.json"


def write(run_dir: Path, clean: CleanPrediction, plan: dict) -> None:
    (run_dir / "predictions").mkdir(parents=True, exist_ok=True)
    clean_path(run_dir, clean.model).write_text(clean.model_dump_json(indent=1), encoding="utf-8")
    plan_path(run_dir, clean.model).write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")


def summary(clean: CleanPrediction) -> str:
    ok = sum(1 for o in clean.ops if o.status == "ok")
    lex = sum(1 for o in clean.ops for c in o.changes if "→" in c and "document" not in c)
    return f"{clean.model} : {ok} opération(s) applicables, {len(clean.ops) - ok} à vérifier, {lex} correction(s) du lexique"
