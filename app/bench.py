"""Test bench of the « Script + IA » reading (user's request 2026-12-20).

The geometry (strikes, « // », arrows, loops, capitals, numbered labels) is done by the code and does not depend on
any model: what changes from one run to another is who transcribes the handwriting. The bench reads the same round
with: the geometry alone (no AI: where the code puts the operations), each local model asked, and Claude if wanted;
and scores each against a gold file.

    .venv\\Scripts\\python -m app.bench <tour> [--models qwen2.5vl:7b,qwen3-vl:8b,minicpm-v:8b] [--claude]
                                                   [--gold fichier.json]
    .venv\\Scripts\\python -m app.bench <tour> --make-gold [--from qwen2.5vl:7b]   (gold pré-rempli à corriger)

Only a round « Récupéré de la tablette » (rounds/<id>/strokes.json). Nothing is written to the Word file or the tablet.
Work files: rounds/<id>/bench/<engine>/ (plan.json, images); report: rounds/<id>/bench.md and bench.csv (Excel, « ; »).
Gold (rounds/<id>/gold.json by default): [{slice_id, edits: [{action, target_text, new_text}]}], actions delete,
replace, insert_after, insert_before, move — the format of samples/revision_gold_page1.json.

Scores:
- F1 / précision / rappel: an operation is right when its kind and its place match (target or anchor) AND its text is
  close enough (CER ≤ 10 %) — what would be written right in the Word file. Only operations that would be written
  (not « À vérifier ») count; the « À vérifier » are counted apart (they cost a click, not a wrong change).
- Endroit: the same pairing without the text: the share of the geometry that is right.
- Ratures: precision / recall of the struck words (deletions and replacements together).
- CER: mean character error rate of the handwriting read, on the paired operations that carry a text.
- Temps: whole reading, per transcription call, per picture; calls, retries, errors, unreadable, unsure.
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

from . import compare

CER_OK = 0.10
DEFAULT_MODELS = ["qwen2.5vl:7b", "qwen3-vl:8b", "minicpm-v:8b"]
GEOMETRY = "Géométrie seule (sans IA)"


def cer(ref: str, hyp: str) -> float:
    """Levenshtein distance / length of the reference, on normalized text (case, apostrophes, spaces)."""
    a, b = compare.norm(ref), compare.norm(hyp)
    if not a:
        return 0.0 if not b else 1.0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return min(1.0, prev[-1] / len(a))


class Timed:
    """Wraps a transcriber: time of each call, pictures, errors, empty and unsure readings."""

    def __init__(self, inner):
        self.inner = inner
        self.times: list[float] = []
        self.images = self.errors = self.empty = self.unsure = self.asked = 0
        self.start = self._sent()
        self.first_metric = len(getattr(inner, "metrics", []) or [])  # Ollama: one measure per answer

    def _sent(self) -> int | None:  # requests counted by the Ollama / Claude clients (`calls`)
        n = getattr(self.inner, "calls", None)
        return n if isinstance(n, int) else None

    def transcribe(self, images):
        return self._count(self._timed(self.inner.transcribe, images), [i for i, _ in images])

    def _count(self, out: dict, ids) -> dict:
        self.images += len(ids)
        for i in ids:
            got = out.get(i)
            if not got or not got[0].strip():
                self.empty += 1
            elif not got[1]:
                self.unsure += 1
        return out

    def _timed(self, fn, *a):
        from .llm.claude import LLMError
        t0 = time.monotonic()
        try:
            return fn(*a)
        except LLMError:
            self.errors += 1
            raise
        finally:
            self.times.append(time.monotonic() - t0)

    def read_insert_page(self, img):
        return self._timed(self.inner.read_insert_page, img)

    @property
    def layer(self) -> bool:  # « Calque + Claude »: the whole notes layer in one picture, then the second opinion
        return getattr(self.inner, "layer", False)

    def read_layer(self, img, ids, facts):
        return self._count(self._timed(self.inner.read_layer, img, ids, facts), ids)

    def second_opinion(self, items):
        self.asked += len(items)
        return self._timed(self.inner.second_opinion, items)

    @property
    def retries(self) -> int:  # requests sent beyond one per call (invalid JSON asked again)
        now = self._sent()
        return 0 if now is None or self.start is None else max(0, now - self.start - len(self.times))


class NoText:
    """No AI at all: every handwritten group is unread. Shows what the geometry alone finds."""
    calls = 0

    def transcribe(self, images):
        return {i: ("", False) for i, _ in images}

    def read_insert_page(self, img):
        from .llm.schemas import InsertPage
        return InsertPage()


FAMILY = {"delete": "strike", "replace": "strike", "insert_after": "insert", "insert_before": "insert",
          "insert": "insert", "move": "move"}
PRED_FAMILY = {"supprimer": "strike", "remplacer": "strike", "reformuler": "strike", "inserer": "insert",
               "renvoi": "insert", "deplacer": "move"}


def written(plan: dict) -> list[dict]:
    """Operations that would be written in the Word file (sure, not « À vérifier »), in the gold's terms."""
    sure = {"edits": [e for e in plan.get("edits", []) if e.get("sur", True)], "inserts": plan.get("inserts", {})}
    return compare.predicted(sure)


def pair(gold: list[dict], pred: list[dict], strict: bool) -> list[tuple[int, int, float]]:
    """One to one, best place first. strict: same kind (delete ≠ replace); otherwise same family (a strike is a strike,
    whatever the text read: the place is what is scored)."""
    cand = []
    for gi, g in enumerate(gold):
        for pi, p in enumerate(pred):
            if strict:
                if p["type"] not in compare.KINDS.get(g["action"], set()) and not (g["action"] == "move" and p["type"] == "deplacer"):
                    continue
            elif PRED_FAMILY.get(p["type"]) != FAMILY.get(g["action"]):
                continue
            key = p["anchor"] if g["action"].startswith("insert") and p["anchor"] else p["target"]
            s = max(compare.similar(g["target"], key), compare.similar(g["target"], p["target"]))
            if s >= compare.MATCH_MIN:
                cand.append((s, gi, pi))
    used_g, used_p, out = set(), set(), []
    for s, gi, pi in sorted(cand, reverse=True):
        if gi not in used_g and pi not in used_p:
            used_g.add(gi)
            used_p.add(pi)
            out.append((gi, pi, s))
    return out


def struck_words(ops: list[dict], key: str, kinds: set[str], kind_key: str) -> Counter:
    return Counter(w for o in ops if o[kind_key] in kinds for w in compare.norm(o[key]).split() if w.isalnum() or len(w) > 1)


def score(gold: list[dict], pred: list[dict]) -> dict:
    strict = pair(gold, pred, True)
    right = [(gi, pi) for gi, pi, _ in strict
             if not gold[gi]["text"] or cer(gold[gi]["text"], pred[pi]["text"]) <= CER_OK]
    place = pair(gold, pred, False)
    cers = [cer(gold[gi]["text"], pred[pi]["text"]) for gi, pi, _ in strict if gold[gi]["text"]]
    p = len(right) / len(pred) if pred else 0.0
    r = len(right) / len(gold) if gold else 0.0
    g_st = struck_words(gold, "target", {"delete", "replace"}, "action")
    p_st = struck_words(pred, "target", {"supprimer", "remplacer"}, "type")
    common = sum((g_st & p_st).values())
    paired_g = {gi for gi, _ in right}
    paired_p = {pi for _, pi in right}
    return {
        "gold": len(gold), "written": len(pred), "right": len(right),
        "precision": p, "recall": r, "f1": 2 * p * r / (p + r) if p + r else 0.0,
        "place": len(place) / len(gold) if gold else 0.0,
        "strike_p": common / sum(p_st.values()) if p_st else 0.0,
        "strike_r": common / sum(g_st.values()) if g_st else 0.0,
        "cer": statistics.mean(cers) if cers else None,
        "missed": [gold[i] for i in range(len(gold)) if i not in paired_g],
        "wrong": [pred[i] for i in range(len(pred)) if i not in paired_p],
    }


def run_one(loop, rid: int, label: str, reader) -> dict:
    """Read round rid with the script engine and this transcriber; never touches the Word file."""
    from . import script_read
    from .llm.claude import LLMError
    r = loop.db.one("SELECT * FROM rounds WHERE id=?", rid)
    rdir = loop.rdir(rid)
    safe = "".join(c if c.isalnum() or c in ".-" else "_" for c in label)[:60]
    timed = Timed(reader)
    t0 = time.monotonic()
    try:
        plan = script_read.analyze(timed, loop.vdir(r["code"], r["n"]), rdir / "returned.pdf", r["code"], r["n"],
                                   rdir / "bench" / safe)
    except LLMError as e:
        return {"label": label, "error": str(e), "seconds": time.monotonic() - t0}
    if getattr(loop, "lexicon", None):  # same as a real round: the author's lexicon applied after the reading
        from . import lexicon
        lexicon.apply_to_plan(plan, loop.lexicon, getattr(loop, "fuzzy_min", 0.85))
    edits = plan.get("edits", [])
    # Ollama: memory of the model (total, and on the graphics card: 0 = it runs on the processor), load time, tokens
    mets = list(getattr(reader, "metrics", []) or [])[timed.first_metric:]
    mem = reader.loaded() if hasattr(reader, "loaded") else {}
    return {"label": label, "plan": plan,
            "ram_go": round(mem["size"] / 1e9, 1) if mem.get("size") else None,
            "vram_go": round(mem["size_vram"] / 1e9, 1) if mem else None,
            "chargement_s": round(sum(m["load_s"] for m in mets), 1) if mets else None,
            "jetons_in": sum(m["prompt_tokens"] for m in mets) if mets else None,
            "jetons_out": sum(m["output_tokens"] for m in mets) if mets else None, "seconds": time.monotonic() - t0, "pred": written(plan),
            "verify": sum(1 for e in edits if e["type"] == "a_verifier" or not e.get("sur", True)),
            "ops": len(edits), "calls": len(timed.times), "images": timed.images, "retries": timed.retries,
            "errors": timed.errors, "empty": timed.empty, "unsure": timed.unsure, "asked": timed.asked,
            "settled": sum(1 for e in edits if e.get("avis")),
            "per_call": statistics.mean(timed.times) if timed.times else 0.0,
            "median_call": statistics.median(timed.times) if timed.times else 0.0,
            "per_image": sum(timed.times) / timed.images if timed.images else 0.0}


def _pct(x) -> str:
    return "—" if x is None else f"{x:.0%}"


def _verify(r: dict) -> str:
    """Points left to check; with « Calque + Claude », how many were asked again and settled by its opinion."""
    return f"{r['verify']}" + (f" (avis : {r['settled']} tranché(s) / {r['asked']})" if r.get("asked") else "")


def _mem(r: dict) -> str:
    """Memory (Go), on the graphics card (Go; 0 = on the processor), load time, tokens in / out; « — » without Ollama."""
    def v(x, unit=""):
        return "—" if x is None else f"{x}{unit}"
    vram = r.get("vram_go")
    on = "—" if vram is None else ("0 (processeur)" if vram == 0 else f"{vram}")
    toks = "—" if r.get("jetons_in") is None else f"{r['jetons_in']} / {r['jetons_out']}"
    return f"{v(r.get('ram_go'), ' Go')} | {on} | {v(r.get('chargement_s'), ' s')} | {toks}"


def report(rows: list[dict], gold: list[dict] | None, rid: int) -> str:
    out = [f"# Banc d'essai « Script + IA » — tour {rid}", "",
           "La géométrie est la même pour tous ; seule la lecture de l'écriture change. « Écrites » = opérations qui "
           "iraient dans le Word ; « À vérifier » = laissées à vous (un clic, pas une erreur).", ""]
    if gold is not None:
        out += [f"Vérité terrain : {len(gold)} opération(s).", "",
                "| Lecture de l'écriture | F1 | Précision | Rappel | Endroit | Ratures P / R | CER | Écrites | À vérifier "
                "| Durée | s / appel | s / image | Appels | Réessais | Erreurs | Illisibles | Incertaines | Mémoire | Go sur la carte graphique "
                "| Chargement | Jetons (entrée / sortie) |",
                "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in sorted(rows, key=lambda r: -(r.get("score") or {}).get("f1", -1)):
            if r.get("error"):
                out.append(f"| {r['label']} | erreur : {r['error']} |" + " |" * 19)
                continue
            s = r["score"]
            out.append(f"| {r['label']} | {s['f1']:.2f} | {_pct(s['precision'])} | {_pct(s['recall'])} | {_pct(s['place'])} "
                       f"| {_pct(s['strike_p'])} / {_pct(s['strike_r'])} | {_pct(s['cer'])} | {s['written']} | {_verify(r)} "
                       f"| {r['seconds']:.0f} s | {r['per_call']:.1f} | {r['per_image']:.1f} | {r['calls']} | {r['retries']} "
                       f"| {r['errors']} | {r['empty']} | {r['unsure']} | {_mem(r)} |")
    else:
        out += ["Sans vérité terrain : seulement le temps et les opérations (`--make-gold` en prépare une à corriger).", "",
                "| Lecture de l'écriture | Écrites | À vérifier | Durée | s / image | Appels | Réessais | Erreurs | Illisibles "
                "| Mémoire | Go sur la carte graphique | Chargement | Jetons (entrée / sortie) |",
                "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in rows:
            if r.get("error"):
                out.append(f"| {r['label']} | erreur : {r['error']} |" + " |" * 11)
            else:
                out.append(f"| {r['label']} | {len(r['pred'])} | {_verify(r)} | {r['seconds']:.0f} s | {r['per_image']:.1f} "
                           f"| {r['calls']} | {r['retries']} | {r['errors']} | {r['empty']} | {_mem(r)} |")
    out.append("")
    for r in rows:
        if r.get("error"):
            continue
        out += [f"## {r['label']}", ""]
        out += [f"- {p['type']} « {p['target'][:80]} »" + (f" → « {p['text'][:80]} »" if p["text"] else "") for p in r["pred"]]
        s = r.get("score")
        if s and s["missed"]:
            out += ["", "Manquées (ou texte mal lu) :"] + [f"- {g['action']} « {g['target'][:80]} »"
                                                         + (f" → « {g['text'][:60]} »" if g["text"] else "") for g in s["missed"]]
        if s and s["wrong"]:
            out += ["", "Écrites à tort (iraient dans le Word) :"] + [f"- {p['type']} « {p['target'][:80]} »"
                                                                      + (f" → « {p['text'][:60]} »" if p["text"] else "")
                                                                      for p in s["wrong"]]
        out.append("")
    return "\n".join(out)


def write_csv(rows: list[dict], path: Path) -> None:
    cols = ["label", "f1", "precision", "recall", "place", "strike_p", "strike_r", "cer", "written", "verify", "seconds",
            "per_call", "per_image", "calls", "retries", "errors", "empty", "unsure", "asked", "settled",
            "ram_go", "vram_go", "chargement_s", "jetons_in", "jetons_out", "error"]
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(cols)
        for r in rows:
            s = r.get("score") or {}
            vals = {**{k: r.get(k, "") for k in cols}, **{k: s.get(k, "") for k in cols if k in s},
                    "written": s.get("written", len(r.get("pred", []))) if not r.get("error") else ""}
            w.writerow([(f"{v:.3f}".replace(".", ",") if isinstance(v, float) else v) for v in (vals[c] for c in cols)])


def make_gold(plan: dict, dst: Path) -> list[dict]:
    """Gold to correct by hand, filled from a reading (sure operations and « À vérifier » with a text)."""
    blocks: dict[str, dict] = {}
    for e in plan.get("edits", []):
        kind, line = e["type"], e.get("ligne") or ""
        slice_id = f"p{e.get('page', 0) + 1}-{line}"
        text = e.get("texte", "")
        if kind == "renvoi":
            text = (plan.get("inserts", {}).get(str(e.get("numero")), {}) or {}).get("texte", "")
        g = {"supprimer": {"action": "delete", "target_text": e.get("cible", "")},
             "remplacer": {"action": "replace", "target_text": e.get("cible", ""), "new_text": text},
             "reformuler": {"action": "replace", "target_text": e.get("cible", ""), "new_text": text},
             "inserer": {"action": "insert_before" if e.get("position") == "avant" else "insert_after",
                         "target_text": e.get("ancre", ""), "new_text": text},
             "renvoi": {"action": "insert_after", "target_text": e.get("ancre", ""), "new_text": text},
             "deplacer": {"action": "move", "target_text": e.get("cible", ""), "new_text": e.get("dest_ancre", "")},
             }.get(kind)
        if g is None:
            if kind == "a_verifier" and text:
                g = {"action": "replace", "target_text": e.get("cible", "") or "??", "new_text": text,
                     "note": "À CORRIGER : marque à vérifier, choisir l'opération ou retirer"}
            else:
                continue
        if not e.get("sur", True):
            g["note"] = "lecture incertaine : vérifier"
        blocks.setdefault(slice_id, {"slice_id": slice_id, "description": (e.get("line") or {}).get("text", "")[:80],
                                     "edits": []})["edits"].append(g)
    data = list(blocks.values())
    dst.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


def run(loop, rid: int, readers: dict[str, object], gold_path: Path | None) -> list[dict]:
    rdir = loop.rdir(rid)
    gold_file = gold_path or (rdir / "gold.json")
    gold = compare.load_gold(gold_file) if gold_file.exists() else None
    rows = []
    for label, reader in readers.items():
        row = run_one(loop, rid, label, reader)
        if gold is not None and not row.get("error"):
            row["score"] = score(gold, row["pred"])
        rows.append(row)
    (rdir / "bench.md").write_text(report(rows, gold, rid), encoding="utf-8")
    write_csv(rows, rdir / "bench.csv")
    return rows


def installed(url: str) -> set[str] | None:
    import httpx
    try:
        with httpx.Client(timeout=5, trust_env=False) as c:  # local server: never through the system proxy
            r = c.get(f"{url.rstrip('/')}/api/tags")
        return {m["name"] for m in r.json().get("models", [])}
    except Exception:  # noqa: BLE001
        return None



def _service(settings):
    """loop + reader of the app (main.build), under the names the agent-taches version used (rev.loop, rev.claude)."""
    from types import SimpleNamespace

    from .main import build
    loop, _worker, claude = build(settings)
    return SimpleNamespace(loop=loop, claude=claude)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.bench")
    ap.add_argument("round", type=int, help="numéro du tour (rounds/<id>), récupéré de la tablette")
    ap.add_argument("--models", default="", help="modèles Ollama, séparés par des virgules "
                    "(défaut : ceux activés dans data/modeles.json, sinon " + ", ".join(DEFAULT_MODELS) + ")")
    ap.add_argument("--claude", action="store_true",
                    help="ajouter Claude : écriture lue groupe par groupe, et « Calque + Claude » (calque entier + avis)")
    ap.add_argument("--gold", type=Path, help="vérité terrain (défaut : rounds/<id>/gold.json)")
    ap.add_argument("--make-gold", action="store_true", help="écrire rounds/<id>/gold.json pré-rempli, à corriger")
    ap.add_argument("--from", dest="from_model", help="--make-gold : lecteur qui pré-remplit (défaut : 1er modèle)")
    ap.add_argument("--force", action="store_true", help="--make-gold : remplacer un gold.json existant")
    a = ap.parse_args(argv)
    from . import config
    from .llm.ollama_vision import OllamaVisionClient
    st = config.load()
    rev = _service(st)
    loop = rev.loop
    if not loop.db.one("SELECT 1 FROM rounds WHERE id=?", a.round):
        print(f"Tour {a.round} introuvable")
        return 1
    if not (loop.rdir(a.round) / "strokes.json").exists():
        print("Ce tour n'a pas les traits de la tablette (retour reçu par courriel ?) : récupérez-le de la tablette.")
        return 1
    from .llm import models_config
    mcfg = models_config.load(loop.s.data_dir)
    models = [m.strip() for m in a.models.split(",") if m.strip()] or mcfg.enabled() or DEFAULT_MODELS
    have = installed(st.ollama_url)
    readers: dict[str, object] = {GEOMETRY: NoText()}
    skipped = []
    for m in models:
        if have is None:
            skipped.append(f"{m} : Ollama injoignable (lancez Ollama)")
        elif m not in have and f"{m}:latest" not in have:
            skipped.append(f"{m} : absent (ollama pull {m})")
        else:
            readers[m] = OllamaVisionClient(st.ollama_url, m, config=mcfg)
    if a.claude:
        cloud = getattr(rev.claude, "clients", {}).get("claude")
        if cloud is not None and hasattr(cloud, "_ask"):
            from .layer_read import LayerReader
            readers["Claude"] = LayerReader(cloud)
            readers["Claude"].layer = False  # groups read one by one, like the local models
            readers["Calque + Claude"] = LayerReader(cloud)
        else:
            skipped.append("Claude : indisponible (Claude Code)")
    for s in skipped:
        print("Ignoré —", s)
    if a.make_gold:
        dst = loop.rdir(a.round) / "gold.json"
        if dst.exists() and not a.force:
            print(f"{dst} existe déjà (--force pour le remplacer)")
            return 1
        label = a.from_model or next((k for k in readers if k != GEOMETRY), GEOMETRY)
        row = run_one(loop, a.round, label, readers.get(label, NoText()))
        if row.get("error"):
            print("Lecture impossible :", row["error"])
            return 1
        make_gold(row["plan"], dst)
        print(f"Vérité terrain pré-remplie : {dst}\nCorrigez-la en regardant les images de "
              f"{loop.rdir(a.round) / 'bench'}, puis relancez sans --make-gold.")
        return 0
    rows = run(loop, a.round, readers, a.gold)
    print((loop.rdir(a.round) / "bench.md").read_text(encoding="utf-8"))
    return 0 if all(not r.get("error") for r in rows) else 2


if __name__ == "__main__":
    sys.exit(main())
