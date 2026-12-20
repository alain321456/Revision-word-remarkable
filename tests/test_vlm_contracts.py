"""Local VLM pipeline: contracts, configuration and prompt files load; CER helper."""
from __future__ import annotations

import json

from conftest import ROOT

from app.vlm import contracts as C
from app.vlm.__main__ import load_models, main
from app.vlm.s02_infer import model_file_name
from app.vlm.s04_benchmark import cer


def test_models_config_loads():
    cfg = load_models()
    assert cfg.defaults["temperature"] == 0.0
    assert any(m.enabled for m in cfg.models)


def test_lexicon_and_prompt_present():
    lex = json.loads((ROOT / "config" / "lexicon.json").read_text(encoding="utf-8"))
    assert set(lex) >= {"exact", "terms"}
    assert '"ops"' in (ROOT / "prompts" / "system_vlm.txt").read_text(encoding="utf-8")


def test_answer_schema_round_trip():
    a = C.VlmAnswer.model_validate({"ops": [{"op": "replace", "target": "chat", "text": "chien", "confidence": 0.9}]})
    assert a.ops[0].op == "replace"
    schema = C.VlmAnswer.model_json_schema()  # sent to Ollama as `format`
    assert "ops" in schema["properties"]


def test_every_applicable_op_maps_to_plan_type():
    assert set(C.PLAN_TYPE) == {"delete", "replace", "insert_before", "insert_after", "comment"}


def test_cer_and_file_names():
    assert cer("accompagnés", "accompagnés") == 0
    assert round(cer("chien", "chein"), 2) == 0.4
    assert model_file_name("qwen2.5vl:7b") == "qwen2.5vl_7b"


def test_cli_bench_without_gold(tmp_path, capsys):
    assert main(["bench", "--run", str(tmp_path)]) == 2
    assert "« gold » crée le modèle" in capsys.readouterr().out
