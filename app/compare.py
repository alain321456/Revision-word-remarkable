"""Compare the two annotation readers (Claude and the local Ollama vision model) on a round already received.

    .venv\\Scripts\\python -m app.compare <round_id> [--gold samples\\revision_gold_page1.json] [--engines claude,local,script]
    .venv\\Scripts\\python -m app.compare --plan data\\revision\\rounds\\12\\plan.json --gold ...   (score only)

Each engine reads the returned PDF into rounds/<id>/compare-<engine>/ (plan.json, crops); the round itself, the Word
file and the tablet are never touched. Writes rounds/<id>/compare.md: operations per engine, time, and when a gold
file is given (list of {slice_id, edits: [{action, target_text, new_text}]}), precision / recall against it."""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import time
import unicodedata
from pathlib import Path

# gold action -> operation types of the plan that can stand for it
KINDS = {
    "delete": {"supprimer"},
    "replace": {"remplacer", "reformuler", "renvoi"},
    "insert_before": {"inserer", "renvoi"},
    "insert_after": {"inserer", "renvoi"},
    "insert": {"inserer", "renvoi"},
}
MATCH_MIN = 0.6


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").replace("’", "'").lower()
    return " ".join(re.findall(r"\w+|[^\w\s]", s))


def similar(a: str, b: str) -> float:
    """1 when equal; a short target fully inside a longer one counts by the share it covers."""
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    r = difflib.SequenceMatcher(None, a, b).ratio()
    short, long_ = sorted((a, b), key=len)
    if len(short) >= 4 and short in long_:
        r = max(r, len(short) / len(long_), 0.75)
    return r


def load_gold(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    out = []
    for block in data if isinstance(data, list) else [data]:
        for e in block.get("edits", []):
            out.append({"action": e.get("action", ""), "target": e.get("target_text", ""),
                        "text": e.get("new_text", ""), "slice": block.get("slice_id", "")})
    return out


def predicted(plan: dict) -> list[dict]:
    """Plan operations in the gold's terms; a renvoi takes the text transcribed from its added page."""
    out = []
    for e in plan.get("edits", []):
        kind = e.get("type", "")
        if kind in ("saut", "commentaire", "a_verifier"):
            continue
        text = e.get("texte", "") or ""
        if kind == "renvoi":
            text = (plan.get("inserts", {}).get(str(e.get("numero")), {}) or {}).get("texte", "") or text
        target = e.get("cible") or e.get("ancre") or ""
        out.append({"type": kind, "target": target, "anchor": e.get("ancre") or "", "text": text})
    return out


def score(gold: list[dict], pred: list[dict]) -> dict:
    """Greedy best-first pairing on the target (anchor for an insertion), same family of operation only."""
    pairs = []
    for gi, g in enumerate(gold):
        for pi, p in enumerate(pred):
            if p["type"] not in KINDS.get(g["action"], set()):
                continue
            key = p["anchor"] if g["action"].startswith("insert") and p["anchor"] else p["target"]
            s = max(similar(g["target"], key), similar(g["target"], p["target"]))
            if s >= MATCH_MIN:
                pairs.append((s, gi, pi))
    used_g, used_p, matched = set(), set(), []
    for s, gi, pi in sorted(pairs, reverse=True):
        if gi in used_g or pi in used_p:
            continue
        used_g.add(gi), used_p.add(pi)
        g, p = gold[gi], pred[pi]
        matched.append({"gold": gi, "pred": pi, "target": round(s, 2),
                        "text": round(similar(g["text"], p["text"]), 2) if g["text"] else None})
    texts = [m["text"] for m in matched if m["text"] is not None]
    return {
        "gold": len(gold), "predicted": len(pred), "matched": len(matched),
        "precision": round(len(matched) / len(pred), 2) if pred else 0.0,
        "recall": round(len(matched) / len(gold), 2) if gold else 0.0,
        "text": round(sum(texts) / len(texts), 2) if texts else None,
        "pairs": matched,
        "missed": [gold[i] for i in range(len(gold)) if i not in used_g],
        "extra": [pred[i] for i in range(len(pred)) if i not in used_p],
    }


def report(results: dict[str, dict], gold: list[dict] | None) -> str:
    lines = ["# Comparaison des lectures d'annotations", ""]
    if gold is not None:
        lines += ["| Moteur | Durée | Opérations | Trouvées / attendues | Précision | Rappel | Texte |",
                  "|---|---|---|---|---|---|---|"]
        for name, r in results.items():
            sc = r.get("score")
            if r.get("error"):
                lines.append(f"| {name} | — | erreur : {r['error']} | | | | |")
            elif sc:
                txt = "—" if sc["text"] is None else f"{sc['text']:.0%}"
                lines.append(f"| {name} | {(str(round(r['seconds'])) + ' s') if 'seconds' in r else '—'} | {sc['predicted']} | {sc['matched']} / "
                             f"{sc['gold']} | {sc['precision']:.0%} | {sc['recall']:.0%} | {txt} |")
        lines.append("")
    for name, r in results.items():
        lines += [f"## {name}", ""]
        if r.get("error"):
            lines += [f"Erreur : {r['error']}", ""]
            continue
        for p in r["pred"]:
            lines.append(f"- **{p['type']}** « {p['target'][:90]} »" + (f" → « {p['text'][:90]} »" if p["text"] else ""))
        sc = r.get("score")
        if sc and sc["missed"]:
            lines += ["", "Attendues mais pas trouvées :"]
            lines += [f"- {g['action']} « {g['target'][:90]} »" for g in sc["missed"]]
        lines.append("")
    return "\n".join(lines)


def run(rev, rid: int, engines: list[str], gold: list[dict] | None) -> dict[str, dict]:
    """Read round `rid` with each engine of the switch (rev.claude); returns {engine label: result}."""
    from . import interpret, script_read
    from .llm.claude import LLMError
    loop, switch = rev.loop, rev.claude
    r = loop.db.one("SELECT * FROM rounds WHERE id=?", rid)
    if r is None:
        raise SystemExit(f"Tour {rid} introuvable")
    rdir = loop.rdir(rid)
    results: dict[str, dict] = {}
    for eng in engines:
        clients = getattr(switch, "clients", None)  # EngineSwitch; a plain client otherwise (tests)
        client = (clients.get("local" if eng == "script" else eng) if clients is not None else switch)
        label = f"{eng} ({getattr(client, 'name', '?')})"
        if client is None:
            results[label] = {"error": "moteur indisponible"}
            continue
        t0 = time.monotonic()
        try:
            how = script_read.analyze if eng == "script" else interpret.analyze
            plan = how(client, loop.vdir(r["code"], r["n"]), rdir / "returned.pdf", r["code"], r["n"],
                       rdir / f"compare-{eng}")
        except LLMError as e:
            results[label] = {"error": str(e)}
            continue
        pred = predicted(plan)
        results[label] = {"seconds": time.monotonic() - t0, "pred": pred,
                          "score": score(gold, pred) if gold is not None else None}
    (rdir / "compare.md").write_text(report(results, gold), encoding="utf-8")
    return results



def _service(settings):
    """loop + reader of the app (main.build), under the names the agent-taches version used (rev.loop, rev.claude)."""
    from types import SimpleNamespace

    from .main import build
    loop, _worker, claude = build(settings)
    return SimpleNamespace(loop=loop, claude=claude)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.compare")
    ap.add_argument("round", nargs="?", type=int, help="numéro du tour (rounds/<id>)")
    ap.add_argument("--gold", type=Path, help="fichier de vérité terrain (JSON)")
    ap.add_argument("--engines", default="claude,local,script")
    ap.add_argument("--plan", type=Path, help="noter un plan.json déjà fait, sans IA")
    a = ap.parse_args(argv)
    gold = load_gold(a.gold) if a.gold else None
    if a.plan:
        pred = predicted(json.loads(a.plan.read_text(encoding="utf-8")))
        res = {a.plan.parent.name: {"pred": pred, "score": score(gold, pred) if gold is not None else None}}
        print(report(res, gold))
        return 0
    if a.round is None:
        ap.error("donner un numéro de tour ou --plan")
    from . import config
    rev = _service(config.load())
    run(rev, a.round, [e.strip() for e in a.engines.split(",") if e.strip()], gold)
    print((rev.loop.rdir(a.round) / "compare.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
