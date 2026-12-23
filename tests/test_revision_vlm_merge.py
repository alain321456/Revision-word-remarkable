"""The 5 points taken from the vlm-local branch of Revision-word-remarkable (2026-12-21): lexicon applied by the code,
bench measures of Ollama, settings per model, Ollama connection (seed, keep_alive, no proxy), conflicts in a paragraph."""
import json

import httpx

from app import bench, lexicon
from app.apply import CONFLICT
from app.llm import models_config
from app.llm.ollama_vision import OllamaVisionClient
from app.llm.schemas import Readings
from test_revision_qa2 import _apply, _text


# 1. lexicon -----------------------------------------------------------------------------------------------------
def test_lexicon_file_exact_and_terms(tmp_path):
    (tmp_path / "lexique.txt").write_text("# termes\nUPE -> UPF\nHEFl → HEFI\némulsifiants\naccompagnés\n", encoding="utf-8")
    lex = lexicon.load(tmp_path)
    assert lex["exact"] == {"UPE": "UPF", "HEFl": "HEFI"}
    assert {"UPF", "HEFI", "émulsifiants", "accompagnés"} <= set(lex["terms"])
    text, ch = lexicon.apply_lexicon("les UPE et emulsifiants accompagnes, UPEX", lex, 0.85)
    assert text == "les UPF et émulsifiants accompagnés, UPEX"  # whole words only: « UPEX » untouched
    assert "UPE → UPF" in ch and "emulsifiants → émulsifiants" in ch


def test_lexicon_json_of_vlm_local(tmp_path):
    (tmp_path / "lexique.json").write_text(json.dumps({"_doc": "x", "exact": {"UPE": "UPF", "_c": "y"}, "terms": ["HEFI"]}),
                                           encoding="utf-8")
    lex = lexicon.load(tmp_path)
    assert lex["exact"] == {"UPE": "UPF"} and lex["terms"] == ["HEFI"]


def test_lexicon_on_the_plan_keeps_the_trace_and_never_the_printed_text():
    lex = {"exact": {"UPE": "UPF"}, "terms": ["UPF"]}
    plan = {"edits": [{"type": "remplacer", "cible": "UPE", "texte": "les UPE", "autre": "UPE"},
                      {"type": "supprimer", "cible": "UPE"}],
            "inserts": {"1": {"texte": "voir UPE"}}}
    assert lexicon.apply_to_plan(plan, lex) == 3
    e = plan["edits"][0]
    assert e["texte"] == "les UPF" and e["autre"] == "UPF" and e["cible"] == "UPE" and e["lexique"] == ["UPE → UPF"]
    assert "lexique" not in plan["edits"][1] and plan["inserts"]["1"]["texte"] == "voir UPF"


def test_lexicon_change_shown_in_the_details(tmp_path):
    res, out, _ = _apply(tmp_path, ["Le projet UPE avance."], [
        {"type": "remplacer", "cible": "avance", "texte": "progresse", "lexique": ["progrese → progresse"]}])
    assert res.applied == 1 and res.details[0]["lexique"] == ["progrese → progresse"]


# 3. settings per model ------------------------------------------------------------------------------------------
def test_models_config_defaults_and_file(tmp_path):
    cfg = models_config.load(tmp_path)
    assert cfg.options("qwen2.5vl:7b") == {"temperature": 0.0, "num_ctx": 16384, "seed": 0}
    assert "gemma3:12b" not in cfg.enabled() and "qwen2.5vl:7b" in cfg.enabled()
    (tmp_path / "modeles.json").write_text(json.dumps({
        "keep_alive": "5m", "fuzzy_min": 0.9, "defaults": {"num_ctx": 4096},
        "models": [{"name": "a:1", "enabled": True, "options": {"num_ctx": 8192}}, {"name": "b:2", "enabled": False}]}))
    cfg = models_config.load(tmp_path)
    assert cfg.keep_alive == "5m" and cfg.fuzzy_min == 0.9 and cfg.enabled() == ["a:1"]
    assert cfg.options("a:1") == {"temperature": 0.0, "num_ctx": 8192, "seed": 0}
    assert cfg.options("b:2")["num_ctx"] == 4096


# 4. Ollama connection, 2. measures ------------------------------------------------------------------------------
def test_ollama_call_seed_keep_alive_options_and_measures():
    seen = []

    def handler(req: httpx.Request):
        if req.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "a:1", "size": 6_400_000_000, "size_vram": 5_100_000_000}]})
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"message": {"content": '{"lectures": []}'}, "load_duration": 7_000_000_000,
                                         "total_duration": 9_000_000_000, "prompt_eval_count": 1200, "eval_count": 40})
    cfg = models_config.ModelsConfig(models=[{"name": "a:1", "options": {"num_ctx": 8192}}])
    c = OllamaVisionClient("http://127.0.0.1:11434", "a:1", http=httpx.Client(transport=httpx.MockTransport(handler)), config=cfg)
    c._ask("sys", "req", [], Readings)
    body = seen[0]
    assert body["keep_alive"] == "10m" and body["options"] == {"temperature": 0.0, "num_ctx": 8192, "seed": 0}
    assert c.metrics == [{"load_s": 7.0, "total_s": 9.0, "prompt_tokens": 1200, "output_tokens": 40}]
    assert c.loaded() == {"size": 6_400_000_000, "size_vram": 5_100_000_000}


def test_ollama_never_through_the_system_proxy(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    c = OllamaVisionClient("http://127.0.0.1:11434", "a:1")
    assert c.http._trust_env is False


def test_bench_report_has_memory_load_and_tokens():
    row = {"label": "a:1", "pred": [], "verify": 0, "seconds": 12.0, "per_image": 1.0, "calls": 3, "retries": 0,
           "errors": 0, "empty": 0, "ram_go": 6.4, "vram_go": 0.0, "chargement_s": 7.0, "jetons_in": 1200, "jetons_out": 40}
    md = bench.report([row], None, 1)
    assert "Go sur la carte graphique" in md and "6.4 Go | 0 (processeur) | 7.0 s | 1200 / 40" in md


# 5. conflicts ---------------------------------------------------------------------------------------------------
def test_overlapping_corrections_both_to_check(tmp_path):
    res, out, _ = _apply(tmp_path, ["Le chat noir dort profondément ici."], [
        {"type": "supprimer", "cible": "noir dort"},
        {"type": "remplacer", "cible": "dort profondément", "texte": "sommeille", "y0": 50.0}])
    assert res.applied == 0 and res.verify == 2
    assert all(CONFLICT in d["raison"] for d in res.details)
    assert _text(out) == "Le chat noir dort profondément ici."


def test_insertion_inside_a_struck_passage_and_two_insertions_at_one_point(tmp_path):
    res, _, _ = _apply(tmp_path, ["Le chat noir dort profondément."], [
        {"type": "supprimer", "cible": "chat noir dort"},
        {"type": "inserer", "ancre": "noir", "texte": "très", "y0": 50.0}])
    assert res.verify == 2 and all(CONFLICT in d["raison"] for d in res.details)
    res, _, _ = _apply(tmp_path, ["Le chat dort."], [
        {"type": "inserer", "ancre": "chat", "texte": "gris"},
        {"type": "inserer", "ancre": "chat", "texte": "noir", "y0": 50.0}])
    assert res.verify == 2


def test_no_conflict_side_by_side_or_same_text_read_twice(tmp_path):
    res, out, _ = _apply(tmp_path, ["Le chat noir dort profondément."], [
        {"type": "supprimer", "cible": "noir"},
        {"type": "remplacer", "cible": "profondément", "texte": "bien", "y0": 50.0},
        {"type": "inserer", "ancre": "dort", "texte": "encore", "y0": 40.0}])
    assert res.verify == 0 and res.applied == 3
    res, _, _ = _apply(tmp_path, ["Le chat dort."], [
        {"type": "inserer", "ancre": "chat", "texte": "gris"},
        {"type": "inserer", "ancre": "chat", "texte": "gris", "y0": 50.0}])
    assert all(CONFLICT not in (d.get("raison") or "") for d in res.details)
