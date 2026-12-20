"""s04_benchmark: gold template (empty / prefilled), matching, scores, report — two simulated models, one good, one bad."""
from __future__ import annotations

import csv
import json
from pathlib import Path

from app.vlm import s03_postprocess as s03
from app.vlm import s04_benchmark as s04
from app.vlm.__main__ import main
from app.vlm.contracts import Gold, ModelsConfig, RawPrediction, RawSlice, VlmAnswer, VlmOp
from test_vlm_post import LEX, _man, _slice

GOLD_OPS = {
    "p1-P1": [{"op": "replace", "target": "chat", "text": "chien"},
              {"op": "insert_after", "anchor": "tapis", "text": "très"}],
    "p1-P2": [{"op": "delete", "target": "Le potentiel", "confidence": 1},  # the one under the ink (2nd line)
              {"op": "comment", "target": "axone myélinisé", "text": "Préciser la vitesse"}],
}
GOOD = {"p1-P1": [{"op": "replace", "target": "chat", "text": "chien"},
                  {"op": "insert_after", "anchor": "tapis", "text": "trés"}],          # CER 0.25 → wrong text
        "p1-P2": [{"op": "delete", "target": "Le potentiel"},
                  {"op": "comment", "target": "axone myélinisé", "text": "Préciser la vitesse"}]}
BAD = {"p1-P1": [{"op": "delete", "target": "chat"},                                  # strike found, wrong kind
                 {"op": "delete", "target": "aliments"}],                             # nothing struck there
       "p1-P2": None}                                                                 # unreadable answer


def _write_run(tmp: Path) -> Path:
    run = tmp / "run"
    (run / "predictions").mkdir(parents=True)
    man = _man(_slice(1), _slice(2, ("rouge", "bleu")))
    (run / "manifest.json").write_text(man.model_dump_json(), encoding="utf-8")
    for name, answers, lat in (("good:7b", GOOD, 4.0), ("bad:8b", BAD, 9.0)):
        slices = [RawSlice(slice_id=sid, answer=VlmAnswer(ops=[VlmOp(**o) for o in ops]), latency_s=lat)
                  if ops is not None else RawSlice(slice_id=sid, error="réponse illisible", latency_s=lat)
                  for sid, ops in answers.items()]
        raw = RawPrediction(model=name, prompt_sha256="x", started="t", slices=slices, vram_bytes=5 * 2**30)
        (run / "predictions" / f"raw_{name.replace(':', '_')}.json").write_text(raw.model_dump_json(), encoding="utf-8")
        clean = s03.postprocess(man, raw, LEX, ModelsConfig())
        s03.write(run, clean, s03.to_plan(man, clean))
    return run


def test_cer():
    assert s04.cer("chien", "chien") == 0 and s04.cer("très", "trés") == 0.25
    assert s04.cer("", "") == 0 and s04.cer("", "x") == 1 and s04.cer("a  b", "a b") == 0


def test_gold_template_empty_and_prefilled(tmp_path: Path, capsys):
    run = _write_run(tmp_path)
    assert main(["gold", "--run", str(run)]) == 0
    gold = Gold.model_validate_json((run / "gold_standard.json").read_text(encoding="utf-8"))
    assert [g.slice_id for g in gold.slices] == ["p1-P1", "p1-P2"] and all(not g.ops for g in gold.slices)
    assert gold.slices[0].image == "slices/p1-P1.png" and gold.slices[1].marks == "M1 rouge, M2 bleu"
    assert main(["gold", "--run", str(run), "--from-model", "good:7b"]) == 2  # never overwrites the user's work
    assert "existe déjà" in capsys.readouterr().out
    assert main(["gold", "--run", str(run), "--from-model", "good:7b", "--force"]) == 0
    gold = Gold.model_validate_json((run / "gold_standard.json").read_text(encoding="utf-8"))
    assert gold.prefilled_from == "good:7b" and [o.op for o in gold.slices[0].ops] == ["replace", "insert_after"]


def test_scores_and_report(tmp_path: Path, capsys):
    run = _write_run(tmp_path)
    gold = Gold(manifest="m", slices=[{"slice_id": k, "ops": v} for k, v in GOLD_OPS.items()])
    (run / "gold_standard.json").write_text(gold.model_dump_json(), encoding="utf-8")
    assert main(["bench", "--run", str(run)]) == 0
    out = capsys.readouterr().out
    assert out.index("good:7b") < out.index("bad:8b")  # best first
    md = (run / "benchmark_report.md").read_text(encoding="utf-8")
    assert "**Meilleur score : good:7b**" in md and "attendu « très », lu « trés »" in md
    assert "p1-P2 delete manqué : « Le potentiel »" in md
    assert "p1-P1 insert_after manqué : « très » après « tapis »" in md
    assert "p1-P1 delete en trop (écrit dans le Word) : « aliments »" in md
    rows = {r["modele"]: r for r in csv.DictReader(open(run / "benchmark_report.csv", encoding="utf-8-sig"), delimiter=";")}
    num = lambda r, k: float(r[k].replace(",", ".")) if r[k] else None  # noqa: E731
    good, bad = rows["good:7b"], rows["bad:8b"]
    assert num(good, "precision") == 0.75 and num(good, "rappel") == 0.75       # 3 of 4 right (« trés »)
    assert num(good, "ratures_rappel") == 1.0 and num(good, "json_valide") == 1.0 and num(good, "ancrage") == 1.0
    assert abs(num(good, "cer") - 0.25 / 3) < 1e-3 and num(good, "s_par_tranche") == 4.0
    assert num(bad, "f1") == 0.0
    assert num(bad, "ratures_rappel") == 0.5 and num(bad, "ratures_precision") == 0.5  # « chat » struck: found
    assert num(bad, "json_valide") == 0.5 and num(bad, "s_par_tranche") == 9.0
    assert int(bad["a_verifier"]) >= 1  # the unreadable slice


def test_matching_is_one_to_one():
    P = s04.Placed
    gold = [P("delete", (0, 5), "", "delete"), P("delete", (10, 15), "", "delete")]
    pred = [P("delete", (0, 5), "", "delete"), P("delete", (1, 5), "", "delete"), P("insert", (12, 12), "x", "insert_after")]
    assert s04.match(gold, pred) == [(0, 0)]
    assert s04.match([P("insert", (12, 12), "x", "")], [P("insert", (14, 14), "x", "")]) == [(0, 0)]
    assert s04.match([P("insert", (12, 12), "x", "")], [P("insert", (20, 20), "x", "")]) == []
