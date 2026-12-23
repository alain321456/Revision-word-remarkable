"""Local reading of the annotations (Ollama vision model) beside Claude: client, engine switch, route, gold scoring."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from PIL import Image

from app import compare, config
from app.llm.claude import LLMError
from app.llm.ollama_vision import OllamaVisionClient
from app.llm.switch import EngineSwitch

GOLD = Path(__file__).resolve().parents[1] / "samples" / "revision_gold_page1.json"
PAGE = {"edits": []}


def _client(handler):
    return OllamaVisionClient("http://ollama", model="vl:test", http=httpx.Client(transport=httpx.MockTransport(handler)))


def _page(c):
    return c.read_page(Image.new("RGB", (2000, 1000), "white"), [], [], [], [], False)


def test_ollama_reads_and_retries_once():
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append(body)
        text = "pas du json" if len(seen) == 1 else json.dumps(PAGE)
        return httpx.Response(200, json={"message": {"content": text}})

    c = _client(handler)
    out = _page(c)
    assert out.edits == [] and c.calls == 2
    first = seen[0]
    assert first["model"] == "vl:test" and first["format"]["type"] == "object"
    assert first["options"]["temperature"] == 0
    assert len(first["messages"][1]["images"]) == 1  # the page, resized
    assert seen[1]["messages"][-1]["role"] == "user"  # asked again with the reason


def test_ollama_errors_in_french():
    with pytest.raises(LLMError, match="ollama pull vl:test"):
        _page(_client(lambda r: httpx.Response(404, text='{"error":"model \\"vl:test\\" not found"}')))

    def down(req):
        raise httpx.ConnectError("refused")

    with pytest.raises(LLMError, match="injoignable"):
        _page(_client(down))
    with pytest.raises(LLMError, match="inexploitable"):
        _page(_client(lambda r: httpx.Response(200, json={"message": {"content": "pas de JSON ici"}})))


class Fake:
    def __init__(self, name):
        self.name, self.calls = name, 0

    def read_page(self, *a):
        self.calls += 1
        return self.name


def test_switch_keeps_choice(tmp_path):
    p = tmp_path / "engine.json"
    sw = EngineSwitch(Fake("C"), Fake("L"), p)
    assert sw.choice == "claude" and sw.read_page() == "C"
    sw.set("local")
    assert sw.read_page() == "L" and sw.calls == 2
    again = EngineSwitch(Fake("C"), Fake("L"), p)
    assert again.choice == "local" and again.describe() == {"choice": "local", "claude": "C", "local": "L", "script": "Script + L",
                                                             "layer": "Calque + Claude"}
    with pytest.raises(ValueError):
        sw.set("autre")
    none = EngineSwitch(None, Fake("L"), tmp_path / "x.json")
    assert none.choice == "local"
    none.set("claude")
    with pytest.raises(LLMError, match="lecture locale"):
        none.read_page()


def test_engine_route(tmp_path):
    pytest.importorskip("httpx")
    from starlette.testclient import TestClient

    from app.api import create_app
    from app.main import build
    s = config.load(env_file=tmp_path / "none.env", docs_dir=tmp_path / "docs", inbox_dir=tmp_path / "inbox",
                    data_dir=tmp_path / "data")
    loop, worker, claude = build(s, uploader=lambda pdf, name: ("test", "doc-1"))
    c = TestClient(create_app(s, loop, worker, "tok", claude, allowed_hosts={"testserver"}))
    h = {"X-Token": "tok"}
    st = c.get("/api/state", headers=h).json()
    assert st["engine"]["local"].startswith("Ollama local")
    assert c.post("/api/engine", headers=h, json={"text": "local"}).status_code == 200
    assert c.get("/api/state", headers=h).json()["engine"]["choice"] == "local"
    assert c.post("/api/engine", headers=h, json={"text": "nimporte"}).status_code == 400
    assert json.loads((s.data_dir / "engine.json").read_text())["choice"] == "local"


def test_gold_scoring():
    gold = compare.load_gold(GOLD)
    assert len(gold) == 13
    plan = {"edits": [
        {"type": "supprimer", "cible": "4-week"},
        {"type": "remplacer", "cible": "balanced 2×2 factorial", "texte": "identical"},
        {"type": "renvoi", "numero": 1, "ancre": "diet quality’s impact", "cible": "diet quality’s impact"},
        {"type": "inserer", "ancre": "high exposure", "texte": "essentially"},
        {"type": "saut", "ancre": "The crossover"},
        {"type": "supprimer", "cible": "Lorem ipsum"},
    ], "inserts": {"1": {"texte": "impact of high exposure to emulsifiers and thickeners"}}}
    pred = compare.predicted(plan)
    assert len(pred) == 5  # the paragraph break is not scored
    sc = compare.score(gold, pred)
    assert sc["matched"] == 4 and sc["precision"] == 0.8 and sc["recall"] == round(4 / 13, 2)
    assert sc["text"] == 1.0 and sc["extra"][0]["target"] == "Lorem ipsum"
    md = compare.report({"essai": {"pred": pred, "score": sc}}, gold)
    assert "4 / 13" in md and "Attendues mais pas trouvées" in md
