"""s02_infer + Ollama client: request sent, lenient reading, retry, rejected ops, timing, errors — Ollama simulated
(fake transport, and a real local HTTP server for the urllib path)."""
from __future__ import annotations

import base64
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from PIL import Image

from app.llm.claude import LLMError
from app.llm.ollama import OllamaClient
from app.vlm import s02_infer as s02
from app.vlm.__main__ import main
from app.vlm.contracts import Manifest, ModelSpec, ModelsConfig, RawPrediction, Slice, SliceMark

SYSTEM = "Règles de lecture (test)."
TEXT = "Le potentiel d'action se propage le long de l'axone myélinisé."


def _run(tmp: Path, n: int = 2) -> Path:
    run = tmp / "run"
    (run / "slices").mkdir(parents=True)
    slices = []
    for i in range(n):
        name = f"slices/p1-P{i}.png"
        Image.new("RGB", (2400, 600), "white").save(run / name)
        slices.append(Slice(id=f"p1-P{i}", page=0, para=i, text=TEXT, box=(0, 0, 600, 150), target_box=(70, 20, 540, 120),
                            marks=[SliceMark(id="M1", color="rouge", box=(80, 30, 150, 40)),
                                   SliceMark(id="M2", color="bleu", box=(10, 50, 60, 70), far=True)],
                            image=name))
    man = Manifest(document="d.docx", source_pdf="r.pdf", created="2026-12-20T00:00:00Z", slices=slices)
    (run / "manifest.json").write_text(man.model_dump_json(), encoding="utf-8")
    return run


class FakeOllama:
    """transport(method, url, body, timeout) → JSON; `answers` = message contents returned in order."""

    def __init__(self, answers, installed=("qwen2.5vl:7b",)):
        self.answers, self.installed, self.requests = list(answers), installed, []

    def __call__(self, method, url, body, timeout):
        path = url.split("11434", 1)[1]
        if path == "/api/tags":
            return {"models": [{"name": m} for m in self.installed]}
        if path == "/api/ps":
            return {"models": [{"name": m, "size": 6 * 2**30, "size_vram": 5 * 2**30} for m in self.installed]}
        self.requests.append(json.loads(body))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return {"message": {"role": "assistant", "content": a}, "total_duration": 2_500_000_000,
                "load_duration": 400_000_000, "prompt_eval_count": 900, "eval_count": 60}


def _cfg():
    return ModelsConfig(models=[ModelSpec(name="qwen2.5vl:7b", options={"num_ctx": 8192})])


def test_request_sent_to_ollama_and_raw_file(tmp_path: Path):
    run = _run(tmp_path)
    ok = json.dumps({"ops": [{"op": "delete", "target": "potentiel", "confidence": 0.9}]})
    fake = FakeOllama([ok, ok])
    pred = s02.infer(run, _cfg().models[0], _cfg(), SYSTEM, OllamaClient(transport=fake))
    r = fake.requests[0]
    assert r["model"] == "qwen2.5vl:7b" and r["stream"] is False
    assert r["options"] == {"temperature": 0.0, "num_ctx": 8192}  # model options over the defaults
    assert r["messages"][0] == {"role": "system", "content": SYSTEM}
    user = r["messages"][1]
    assert f"«{TEXT}»" in user["content"]
    assert "M1 : rouge (correction), sur le texte" in user["content"]
    assert "M2 : bleu (commentaire), dans la marge de gauche ; elle s'étend jusqu'à un autre paragraphe" in user["content"]
    img = Image.open(io.BytesIO(base64.b64decode(user["images"][0])))
    assert max(img.size) == 1344  # resized to image_max_side
    assert r["format"]["properties"]["ops"]["type"] == "array" and "$defs" not in json.dumps(r["format"])
    saved = RawPrediction.model_validate_json(s02.raw_path(run, "qwen2.5vl:7b").read_text(encoding="utf-8"))
    assert saved == pred and saved.prompt_sha256 == s02.prompt_sha256(SYSTEM)
    s0 = saved.slices[0]
    assert s0.answer.ops[0].target == "potentiel" and s0.attempts == 1 and not s0.error
    assert (s0.prompt_tokens, s0.output_tokens, round(s0.load_s, 1)) == (900, 60, 0.4)
    assert saved.vram_bytes == 5 * 2**30 and saved.finished
    assert "2/2 tranche(s) lues, 2 opération(s), 0 rejetée(s)" in s02.summary(saved)
    assert "5.0 Go sur la carte graphique" in s02.summary(saved)


def test_invalid_json_is_retried_then_recorded(tmp_path: Path):
    run = _run(tmp_path)
    fake = FakeOllama(["je ne sais pas", '{"ops": []}', "toujours pas", "non plus"])
    pred = s02.infer(run, _cfg().models[0], _cfg(), SYSTEM, OllamaClient(transport=fake))
    assert pred.slices[0].attempts == 2 and pred.slices[0].answer.ops == [] and not pred.slices[0].error
    assert "Réponds UNIQUEMENT" in fake.requests[1]["messages"][1]["content"]
    assert pred.slices[1].answer is None and pred.slices[1].error.startswith("réponse illisible")
    assert "1/2 tranche(s) lues" in s02.summary(pred)


@pytest.mark.parametrize("text,ops,rejected", [
    ('```json\n{"ops": [{"op": "Replace", "target": "axone", "text": "neurone"}]}\n```', ["replace"], 0),
    ('[{"op": "delete", "target": "le"}]', ["delete"], 0),
    ('{"operations": [{"op": "insert_after", "anchor": "le", "text": "très"}]}', ["insert_after"], 0),
    ('{"op": "comment", "target": "axone", "text": "source ?"}', ["comment"], 0),
    ('Voici : {"ops": [{"op": "move", "target": "x"}, {"op": "delete", "target": "le", "confidence": 3}, '
     '{"op": "uncertain", "text": "?", "confidence": "0.4", "note": null}]}', ["uncertain"], 2),
])
def test_lenient_reading(text, ops, rejected):
    ans, rej = s02.parse_answer(text)
    assert [o.op for o in ans.ops] == ops and len(rej) == rejected


def test_unreadable_answer_raises():
    with pytest.raises(ValueError):
        s02.parse_answer('{"a": [1], "b": [2]}')
    with pytest.raises(ValueError):
        s02.parse_answer("rien")


def test_model_missing_or_ollama_down_stops_the_model(tmp_path: Path):
    import urllib.error
    run = _run(tmp_path)
    fake = FakeOllama([urllib.error.URLError("refused")])
    pred = s02.infer(run, _cfg().models[0], _cfg(), SYSTEM, OllamaClient(transport=fake))
    assert "Ollama injoignable" in pred.error and len(pred.slices) == 1 and len(fake.requests) == 1
    assert "ARRÊT" in s02.summary(pred)


def test_cli_infer_skips_models_not_installed(tmp_path: Path, monkeypatch, capsys):
    import app.vlm.__main__ as cli
    run = _run(tmp_path, 1)
    fake = FakeOllama(['{"ops": []}'])
    monkeypatch.setattr("app.llm.ollama._http", fake)
    assert cli.main(["infer", "--run", str(run)]) == 0  # config/models.json: qwen2.5vl:7b installed, others not
    out = capsys.readouterr().out
    assert "qwen3-vl:8b : absent d'Ollama, ignoré" in out and "qwen2.5vl:7b : 1/1 tranche(s) lues" in out
    assert main(["infer", "--run", str(tmp_path / "vide")]) == 2


class _Handler(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a):  # quiet
        pass

    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(200, {"models": [{"name": "minicpm-v:8b"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.seen.append(body)
        if body["model"] != "minicpm-v:8b":
            return self._send(404, {"error": f"model '{body['model']}' not found"})
        self._send(200, {"message": {"content": '{"ops": []}'}, "eval_count": 3})


def test_real_http_path_and_errors():
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = OllamaClient(f"http://127.0.0.1:{srv.server_port}", timeout=10)
        assert c.models() == ["minicpm-v:8b"]
        rep = c.chat("minicpm-v:8b", "s", "u", [Image.new("RGB", (10, 10))], options={"temperature": 0})
        assert rep.content == '{"ops": []}' and rep.output_tokens == 3 and rep.latency_s > 0
        with pytest.raises(LLMError, match="ollama pull qwen3-vl:8b"):
            c.chat("qwen3-vl:8b", "s", "u")
    finally:
        srv.shutdown()
        srv.server_close()
    with pytest.raises(LLMError, match="injoignable"):
        OllamaClient(f"http://127.0.0.1:{srv.server_port}", timeout=2).models()
