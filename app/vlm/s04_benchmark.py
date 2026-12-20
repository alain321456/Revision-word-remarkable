"""s04a — every model's predictions vs gold_standard.json → benchmark_report.md + .csv. §3 s04_benchmark.

Scored on the slices of the gold only (a gold slice with no operation = ink that asks for nothing). What is scored is
what would reach the Word file: the clean operations with status « ok »; warnings are counted apart (they cost the user
a check, they never corrupt the text).

Matching a predicted operation with a gold one: same slice, same kind (delete, replace, insert, comment), same place —
overlapping text (character overlap / union ≥ 0.5) for delete / replace / comment, insertion point within 3 characters
for insert_before / insert_after (both are compared as a point in the paragraph). One gold op ↔ at most one prediction.

Per model:
- strikes (delete + replace): recall and precision of the struck text;
- transcription: mean CER of the handwritten text on matched replace / insert / comment;
- correct operations: matched AND (no text, or CER ≤ 0.10) → precision, recall, F1 (the main score);
- flags: gold flag_arrow / uncertain whose slice got at least one « À vérifier »;
- valid JSON (% of slices read), anchored (% of the model's own edit operations found in the paragraph);
- seconds per slice (mean, median), load time, memory on the graphics card.
"""
from __future__ import annotations

import csv
import statistics
from dataclasses import dataclass, field
from pathlib import Path

from .contracts import CleanOp, CleanPrediction, Gold, GoldSlice, Manifest, RawPrediction, Slice, VlmOp
from .s03_postprocess import CORRECTION_COLORS, INSERTS, clean_path, resolve

CER_OK = 0.10
OVERLAP_MIN = 0.5
POINT_TOL = 3
FAMILY = {"delete": "delete", "replace": "replace", "insert_before": "insert", "insert_after": "insert",
          "comment": "comment"}


def cer(ref: str, hyp: str) -> float:
    """Character error rate: Levenshtein distance / len(ref) (1.0 if ref is empty and hyp is not)."""
    ref, hyp = " ".join(ref.split()), " ".join(hyp.split())
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, a in enumerate(ref, 1):
        cur = [i]
        for j, b in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a != b)))
        prev = cur
    return prev[-1] / len(ref)


# ------------------------------------------------------------------------------------------------------- places
@dataclass
class Placed:
    family: str
    span: tuple[int, int] | None      # struck / commented text, or (point, point) for an insertion
    text: str
    op: str
    label: str = ""                   # for the report: « mots » or « texte » après « ancre »


def _place(s: Slice, op: VlmOp, span: tuple[int, int] | None = None) -> Placed | None:
    fam = FAMILY.get(op.op)
    if fam is None:
        return None
    if span is None:
        needle = op.anchor if op.op in INSERTS else op.target
        if fam == "comment" and not needle.strip():
            span = (0, len(s.text))
        else:
            span, _ = resolve(s, needle, 0.85, CORRECTION_COLORS if fam != "comment" else {"bleu"})
    if op.op in INSERTS:
        label = f"« {op.text[:40]} » {'après' if op.op == 'insert_after' else 'avant'} « {op.anchor[:30]} »"
    else:
        label = f"« {op.target[:40]} »" + (f" → « {op.text[:40]} »" if op.text else "")
    if span is not None and op.op in INSERTS:
        p = span[1] if op.op == "insert_after" else span[0]
        span = (p, p)
    return Placed(fam, span, op.text, op.op, label)


def _score(g: Placed, p: Placed) -> float:
    """0 = different places; higher = better match."""
    if g.family != p.family or g.span is None or p.span is None:
        return 0.0
    if g.family == "insert":
        d = abs(g.span[0] - p.span[0])
        return 1.0 - d / 10 if d <= POINT_TOL else 0.0
    inter = min(g.span[1], p.span[1]) - max(g.span[0], p.span[0])
    union = max(g.span[1], p.span[1]) - min(g.span[0], p.span[0])
    r = inter / union if union > 0 else 0.0
    return r if r >= OVERLAP_MIN else 0.0


def match(gold: list[Placed], pred: list[Placed]) -> list[tuple[int, int]]:
    """Greedy best-first one-to-one matching: (gold index, pred index)."""
    pairs = sorted(((_score(g, p), i, j) for i, g in enumerate(gold) for j, p in enumerate(pred)), reverse=True)
    used_g, used_p, out = set(), set(), []
    for sc, i, j in pairs:
        if sc <= 0 or i in used_g or j in used_p:
            continue
        used_g.add(i)
        used_p.add(j)
        out.append((i, j))
    return out


# ------------------------------------------------------------------------------------------------------- scoring
@dataclass
class Score:
    model: str
    slices: int = 0
    gold_ops: int = 0
    applied: int = 0                 # predicted ops that would be written (status ok)
    warnings: int = 0                # « À vérifier » on gold slices
    correct: int = 0
    strike_gold: int = 0
    strike_found: int = 0
    strike_pred: int = 0
    strike_right: int = 0
    cer_values: list[float] = field(default_factory=list)
    flags_gold: int = 0
    flags_seen: int = 0
    json_ok: int = 0
    json_total: int = 0
    anchored: int = 0
    anchorable: int = 0
    latencies: list[float] = field(default_factory=list)
    load_s: float = 0.0
    vram_gb: float = 0.0
    size_gb: float = 0.0
    errors: list[str] = field(default_factory=list)

    @staticmethod
    def _ratio(a: int, b: int) -> float | None:
        return a / b if b else None

    def metrics(self) -> dict:
        p = self._ratio(self.correct, self.applied)
        r = self._ratio(self.correct, self.gold_ops)
        f1 = 2 * p * r / (p + r) if p is not None and r is not None and p + r else (0.0 if self.gold_ops else None)
        return {
            "modele": self.model, "f1": f1, "precision": p, "rappel": r,
            "ratures_rappel": self._ratio(self.strike_found, self.strike_gold),
            "ratures_precision": self._ratio(self.strike_right, self.strike_pred),
            "cer": statistics.fmean(self.cer_values) if self.cer_values else None,
            "signalements": self._ratio(self.flags_seen, self.flags_gold),
            "json_valide": self._ratio(self.json_ok, self.json_total),
            "ancrage": self._ratio(self.anchored, self.anchorable),
            "a_verifier": self.warnings, "appliquees": self.applied, "attendues": self.gold_ops,
            "s_par_tranche": statistics.fmean(self.latencies) if self.latencies else None,
            "s_mediane": statistics.median(self.latencies) if self.latencies else None,
            "chargement_s": self.load_s, "vram_go": self.vram_gb, "memoire_go": self.size_gb,
        }


def score_model(man: Manifest, gold: Gold, raw: RawPrediction, clean: CleanPrediction) -> Score:
    sc = Score(raw.model)
    slices = {s.id: s for s in man.slices}
    gold_by = {g.slice_id: g for g in gold.slices if g.slice_id in slices}
    sc.slices = len(gold_by)
    for rs in raw.slices:  # JSON validity and speed: every slice the model read
        sc.json_total += 1
        sc.json_ok += rs.answer is not None
        if rs.answer is not None:
            sc.latencies.append(rs.latency_s)
        sc.load_s += rs.load_s
    sc.vram_gb, sc.size_gb = raw.vram_bytes / 2**30, raw.size_bytes / 2**30
    for o in clean.ops:  # anchoring: the model's own edit operations found in the paragraph
        if FAMILY.get(o.op) and not (o.op == "comment" and not o.target.strip()):
            sc.anchorable += 1
            sc.anchored += o.span is not None
    ops_by: dict[str, list[CleanOp]] = {}
    for o in clean.ops:
        ops_by.setdefault(o.slice_id, []).append(o)
    for sid, g in gold_by.items():
        s = slices[sid]
        mine = ops_by.get(sid, [])
        sc.warnings += sum(1 for o in mine if o.status != "ok")
        flags = [o for o in g.ops if o.op in ("flag_arrow", "uncertain")]
        sc.flags_gold += len(flags)
        if flags and any(o.status != "ok" for o in mine):
            sc.flags_seen += len(flags)
        gp = [x for x in (_place(s, o) for o in g.ops) if x is not None]
        applied = [o for o in mine if o.status == "ok" and FAMILY.get(o.op)]
        pp = [_place(s, o, o.span) for o in applied]
        pp = [x for x in pp if x is not None]
        sc.gold_ops += len(gp)
        sc.applied += len(pp)
        pairs = match(gp, pp)
        matched_g = {i for i, _ in pairs}
        for i, j in pairs:
            g_op, p_op = gp[i], pp[j]
            c = cer(g_op.text, p_op.text) if g_op.text or g_op.family in ("replace", "insert", "comment") else 0.0
            if g_op.family in ("replace", "insert", "comment"):
                sc.cer_values.append(c)
            if c <= CER_OK:
                sc.correct += 1
            else:
                sc.errors.append(f"{sid} {g_op.op} : attendu « {g_op.text[:40]} », lu « {p_op.text[:40]} »")
        for i, g_op in enumerate(gp):
            if i not in matched_g:
                sc.errors.append(f"{sid} {g_op.op} manqué : {g_op.label}")
        matched_p = {j for _, j in pairs}
        for j, p_op in enumerate(pp):
            if j not in matched_p:
                sc.errors.append(f"{sid} {p_op.op} en trop (écrit dans le Word) : {p_op.label}")
        strikes_g = [i for i, x in enumerate(gp) if x.family in ("delete", "replace")]
        strikes_p = [j for j, x in enumerate(pp) if x.family in ("delete", "replace")]
        sc.strike_gold += len(strikes_g)
        sc.strike_pred += len(strikes_p)
        # strikes: delete and replace both mean « these words are struck »: matched regardless of the two kinds
        sg = [Placed("strike", gp[i].span, "", gp[i].op) for i in strikes_g]
        sp = [Placed("strike", pp[j].span, "", pp[j].op) for j in strikes_p]
        hits = match(sg, sp)
        sc.strike_found += len(hits)
        sc.strike_right += len(hits)
    return sc


# ------------------------------------------------------------------------------------------------------- report
def _fmt(v, pct=True) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v * 100:.0f} %" if pct else f"{v:.1f}".replace(".", ",")
    return str(v)


COLUMNS = [("modele", "Modèle", None), ("f1", "F1", True), ("precision", "Précision", True), ("rappel", "Rappel", True),
           ("ratures_rappel", "Ratures : rappel", True), ("ratures_precision", "Ratures : précision", True),
           ("cer", "CER manuscrit", True), ("signalements", "Flèches/doutes signalés", True),
           ("json_valide", "JSON valide", True), ("ancrage", "Ancrage", True), ("appliquees", "Appliquées", None),
           ("a_verifier", "À vérifier", None), ("s_par_tranche", "s/tranche", False), ("s_mediane", "s médiane", False),
           ("vram_go", "Go carte graphique", False)]


def report(scores: list[Score], gold: Gold, man: Manifest) -> tuple[str, list[dict]]:
    rows = sorted((s.metrics() for s in scores), key=lambda m: (-(m["f1"] or 0), m["s_par_tranche"] or 1e9))
    n_gold = sum(len(g.ops) for g in gold.slices)
    out = ["# Banc d'essai — modèles vision locaux", "",
           f"Document : {man.document} · {len(gold.slices)} tranche(s) de référence · {n_gold} opération(s) attendue(s)"
           + (f" · gold pré-rempli depuis {gold.prefilled_from}, corrigé à la main" if gold.prefilled_from else ""), "",
           "| " + " | ".join(c[1] for c in COLUMNS) + " |", "|" + "---|" * len(COLUMNS)]
    for m in rows:
        out.append("| " + " | ".join(_fmt(m[k], pct) if pct is not None else _fmt(m[k]) for k, _, pct in COLUMNS) + " |")
    out += ["", "F1 = opérations correctes (bon endroit, bon texte : CER ≤ 10 %) sur les opérations appliquées (précision) et "
            "attendues (rappel). Les « À vérifier » ne corrompent jamais le texte mais demandent une vérification.", ""]
    if rows:
        best = rows[0]
        out.append(f"**Meilleur score : {best['modele']}** (F1 {_fmt(best['f1'])}, {_fmt(best['s_par_tranche'], False)} s par tranche).")
        out.append("")
    for s in sorted(scores, key=lambda x: x.model):
        if s.errors:
            out.append(f"## Écarts — {s.model}")
            out += [f"- {e}" for e in s.errors[:30]]
            if len(s.errors) > 30:
                out.append(f"- … et {len(s.errors) - 30} autre(s)")
            out.append("")
    return "\n".join(out), rows


def benchmark(run_dir: Path, gold_path: Path, models: list[str] | None = None) -> tuple[Path, list[dict]]:
    man = Manifest.model_validate_json((run_dir / "manifest.json").read_text(encoding="utf-8"))
    gold = Gold.model_validate_json(gold_path.read_text(encoding="utf-8"))
    scores = []
    for f in sorted((run_dir / "predictions").glob("raw_*.json")):
        raw = RawPrediction.model_validate_json(f.read_text(encoding="utf-8"))
        if models and raw.model not in models:
            continue
        cp = clean_path(run_dir, raw.model)
        if not cp.exists():
            raise FileNotFoundError(f"{cp.name} absent : lancer « post » d'abord")
        clean = CleanPrediction.model_validate_json(cp.read_text(encoding="utf-8"))
        scores.append(score_model(man, gold, raw, clean))
    text, rows = report(scores, gold, man)
    md = run_dir / "benchmark_report.md"
    md.write_text(text, encoding="utf-8")
    with open(run_dir / "benchmark_report.csv", "w", newline="", encoding="utf-8-sig") as fh:  # opens in Excel
        w = csv.DictWriter(fh, fieldnames=list(rows[0]) if rows else ["modele"], delimiter=";")
        w.writeheader()
        for r in rows:
            w.writerow({k: (f"{v:.4f}".replace(".", ",") if isinstance(v, float) else v) for k, v in r.items()})
    return md, rows


# ------------------------------------------------------------------------------------------------------- gold template
def gold_template(run_dir: Path, prefill_model: str | None = None) -> Gold:
    """gold_standard.json to fill in by hand: one entry per slice (image, text, marks as help), ops empty — or copied
    from a model's clean answer (warnings included, as plain ops) so that correcting is faster than typing."""
    man = Manifest.model_validate_json((run_dir / "manifest.json").read_text(encoding="utf-8"))
    pre: dict[str, list[VlmOp]] = {}
    if prefill_model:
        clean = CleanPrediction.model_validate_json(clean_path(run_dir, prefill_model).read_text(encoding="utf-8"))
        for o in clean.ops:
            if o.reason.startswith(("réponse du modèle", "paragraphe annoté non lu", "opération hors format")):
                continue
            pre.setdefault(o.slice_id, []).append(VlmOp(op=o.op, target=o.target, text=o.text, anchor=o.anchor,
                                                        confidence=1.0, note=o.note))
    gold = Gold(manifest=str(run_dir / "manifest.json"), prefilled_from=prefill_model or "")
    for s in man.slices:
        gold.slices.append(GoldSlice(slice_id=s.id, ops=pre.get(s.id, []), image=s.image, text=s.text,
                                     marks=", ".join(f"{m.id} {m.color}" for m in s.marks)))
    return gold

