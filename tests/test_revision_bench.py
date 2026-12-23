"""Test bench of the « Script + IA » reading: same round, several transcribers, scored against a gold file."""
from __future__ import annotations

import json
from pathlib import Path

from app import bench
from app.llm.claude import LLMError
from app.llm.schemas import InsertPage
from revision_helpers import needs_soffice
from test_revision_script import Reader, script_round

GOLD = [
    {"slice_id": "p1-L1", "edits": [
        {"action": "replace", "target_text": "très", "new_text": "fort"},
        {"action": "insert_after", "target_text": "ions est essentiel.", "new_text": "surtout chez l'adulte"},
        {"action": "delete", "target_text": "de la membrane."},
        {"action": "delete", "target_text": "La"},
        {"action": "replace", "target_text": "myéline", "new_text": "Myéline"},
    ]},
]


class Sloppy(Reader):
    """Reads every group, but badly (a local model having a bad day)."""

    def transcribe(self, images):
        good = super().transcribe(images)
        return {i: ({"fort": "for", "M": "N"}.get(t, "surtou chez l'adulle"), s) for i, (t, s) in good.items()}


class Broken:
    calls = 0

    def transcribe(self, images):
        raise LLMError("Ollama est injoignable")

    def read_insert_page(self, img):
        return InsertPage()


def test_cer_and_score_units():
    assert bench.cer("fort", "fort") == 0 and bench.cer("fort", "for") == 0.25 and bench.cer("", "x") == 1
    gold = [{"action": "replace", "target": "très", "text": "fort"}, {"action": "delete", "target": "La", "text": ""}]
    s = bench.score(gold, [{"type": "remplacer", "target": "très", "anchor": "", "text": "for"},
                           {"type": "supprimer", "target": "La", "anchor": "", "text": ""}])
    assert s["right"] == 1 and s["place"] == 1.0 and s["strike_r"] == 1.0 and s["cer"] == 0.25


@needs_soffice
def test_bench_ranks_good_reader_first(tmp_path: Path):
    lp, r = script_round(tmp_path, Reader())
    rid = r["id"]
    (lp.rdir(rid) / "gold.json").write_text(json.dumps(GOLD, ensure_ascii=False), encoding="utf-8")
    rows = bench.run(lp, rid, {bench.GEOMETRY: bench.NoText(), "bon": Reader(), "brouillon": Sloppy(),
                               "panne": Broken()}, None)
    by = {x["label"]: x for x in rows}
    good, bad, geo = by["bon"]["score"], by["brouillon"]["score"], by[bench.GEOMETRY]["score"]
    assert good["f1"] == 1.0 and good["cer"] == 0.0, good
    assert bad["f1"] < good["f1"] and bad["cer"] > 0.1
    # same geometry; the capital read « N » over « myéline » does not fit the word: left to the user, not written
    assert bad["place"] == 0.8 and by["brouillon"]["verify"] == 1 and by["bon"]["verify"] == 0
    assert geo["strike_r"] > 0 and geo["f1"] < good["f1"]
    assert by["bon"]["images"] == 3 and by["bon"]["calls"] == 1 and by["bon"]["errors"] == 0
    assert "injoignable" in by["panne"]["error"]
    md = (lp.rdir(rid) / "bench.md").read_text(encoding="utf-8")
    assert md.index("| bon |") < md.index("| brouillon |")  # best F1 first
    csv_text = (lp.rdir(rid) / "bench.csv").read_text(encoding="utf-8-sig")
    assert csv_text.splitlines()[0].startswith("label;f1;") and "panne" in csv_text
    assert (lp.rdir(rid) / "bench" / "bon" / "plan.json").exists()
    # the round itself is untouched
    assert lp.db.one("SELECT status FROM rounds WHERE id=?", rid)["status"] == "APPLIQUE"


@needs_soffice
def test_make_gold_prefills_from_a_reading(tmp_path: Path):
    lp, r = script_round(tmp_path, Reader())
    row = bench.run_one(lp, r["id"], "bon", Reader())
    dst = lp.rdir(r["id"]) / "gold.json"
    bench.make_gold(row["plan"], dst)
    from app import compare
    gold = compare.load_gold(dst)
    s = bench.score(gold, row["pred"])
    assert s["f1"] == 1.0 and {g["action"] for g in gold} >= {"replace", "delete", "insert_after"}
