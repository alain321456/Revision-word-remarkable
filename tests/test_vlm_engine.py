"""AI_ENGINE=ollama in the loop (V6): Word → v1 → pen strokes → local model (Ollama simulated) → tracked changes → v2;
Ollama down → ERREUR then « Relancer »; configuration and window images."""
from __future__ import annotations

import json
import urllib.error
from pathlib import Path

from docx import Document

from app import config
from app.api import IMAGE_RE
from app.db import Database
from app.docx_ops.textmodel import paragraph_texts
from app.llm.ollama import OllamaClient
from app.loop import Loop
from app.main import build, make_ollama_engine
from app.pdf_ops import export
from app.vlm.engine import VlmEngine
from conftest import FakeClaude, draw, make_docx, needs_soffice, word_box

TEXT = ["Le transport très rapide des ions est essentiel.",
        "Les canaux sodiques s'ouvrent pendant la dépolarisation de la membrane.",
        "La myéline accélère la conduction saltatoire."]
ANSWERS = {"Le transport": '{"ops": [{"op": "delete", "target": "très", "confidence": 0.95}]}',
           "Les canaux": '{"ops": [{"op": "comment", "target": "canaux sodiques", "text": "Préciser lesquels"}]}'}


class FakeOllama:
    def __init__(self):
        self.down, self.chats = False, []

    def __call__(self, method, url, body, timeout):
        if self.down:
            raise urllib.error.URLError("connexion refusée")
        if url.endswith("/api/ps"):
            return {"models": [{"name": "qwen3-vl:8b", "size": 7 * 2**30, "size_vram": 7 * 2**30}]}
        user = json.loads(body)["messages"][1]["content"]
        self.chats.append(user)
        return {"message": {"content": next((v for k, v in ANSWERS.items() if f"«{k}" in user), '{"ops": []}')}}


def _settings(tmp: Path, **kw):
    return config.load(env_file=tmp / "none.env", docs_dir=tmp / "docs", inbox_dir=tmp / "inbox", data_dir=tmp / "data",
                       ai_engine="ollama", anthropic_api_key="", claude_code_path=str(tmp / "absent"), **kw)


def _loop(tmp: Path, fake: FakeOllama, reader=None):
    s = _settings(tmp)
    engine = make_ollama_engine(s, OllamaClient(transport=fake))
    engine.inserts_reader = reader
    sent = []
    lp = Loop(s, Database(s.db_path), engine, uploader=lambda pdf, name: sent.append((pdf, name)) or "test",
              exporter=lambda src, dst: export.to_pdf(src, dst, "libreoffice"))
    return lp, sent


def _annotate(lp, code: str, name: str, added: bool) -> None:
    v1 = lp.vdir(code, 1) / "sent.pdf"
    x0, y0, x1, y1 = word_box(v1, 0, "très")
    cx0, cy0, cx1, cy1 = word_box(v1, 0, "canaux")
    mid = (y0 + y1) / 2
    draw(v1, lp.s.inbox_dir / name, {0: [("rouge", [(x0 - 1, mid), (x1 + 1, mid)]),
                                         ("bleu", [(cx0, cy1 + 2), (cx1 + 40, cy1 + 2)])]},
         {0: [("noir", [(80, 100), (300, 100)])]} if added else None)


@needs_soffice
def test_full_round_with_the_local_model(tmp_path: Path):
    fake = FakeOllama()
    claude = FakeClaude(inserts={1: ", surtout dans les neurones myélinisés"})  # transcribes the added page
    lp, sent = _loop(tmp_path, fake, claude)
    make_docx(lp.s.docs_dir / "Chapitre 3.docx", TEXT)
    lp.tick()
    code = lp.db.one("SELECT code FROM documents")["code"]
    _annotate(lp, code, f"REV-{code} v1 - Chapitre 3.pdf", added=True)
    lp.tick()
    lp.tick()
    r = lp.db.one("SELECT * FROM rounds")
    assert r["status"] == "APPLIQUE", r["message"]
    assert (r["applied"], r["comments"]) == (1, 1) and r["verify"] >= 1  # renvoi: transcribed, number not placed
    assert len(fake.chats) == 2 and all("«" in u for u in fake.chats)  # one call per annotated paragraph
    master = Document(str(lp.s.docs_dir / "Chapitre 3.docx"))
    assert paragraph_texts(master.element.body)[0] == "Le transport rapide des ions est essentiel."
    comments = [c.text for c in master.comments]
    assert "Préciser lesquels" in comments
    assert any("surtout dans les neurones myélinisés" in c and "À vérifier" in c for c in comments)
    rdir = lp.rdir(r["id"])
    plan = json.loads((rdir / "plan.json").read_text(encoding="utf-8"))
    assert plan["engine"] == "Ollama (local) · qwen3-vl:8b"
    crops = {c for e in plan["edits"] for c in e["crops"]}
    assert crops and all(IMAGE_RE.match(c) and (rdir / c).exists() for c in crops)  # the window can show them
    assert (rdir / "vlm" / "manifest.json").exists() and (rdir / "vlm" / "predictions").is_dir()  # kept for the bench
    assert lp.db.one("SELECT * FROM documents")["version"] == 2 and sent[-1][1].startswith(f"REV-{code} v2")


@needs_soffice
def test_ollama_down_then_retry(tmp_path: Path):
    fake = FakeOllama()
    lp, _ = _loop(tmp_path, fake)
    make_docx(lp.s.docs_dir / "Note.docx", TEXT)
    lp.tick()
    code = lp.db.one("SELECT code FROM documents")["code"]
    fake.down = True
    _annotate(lp, code, f"REV-{code} v1 - Note.pdf", added=False)
    lp.tick()
    lp.tick()
    r = lp.db.one("SELECT * FROM rounds")
    assert r["status"] == "ERREUR" and "Ollama injoignable" in r["message"]
    assert "Ollama injoignable" in lp.db.one("SELECT message FROM documents")["message"]
    fake.down = False
    lp.retry_round(r["id"])  # « Relancer »
    assert lp.db.one("SELECT status FROM rounds")["status"] == "APPLIQUE"
    assert paragraph_texts(Document(str(lp.s.docs_dir / "Note.docx")).element.body)[0].startswith("Le transport rapide")


@needs_soffice
def test_clean_return_never_calls_the_model(tmp_path: Path):
    fake = FakeOllama()
    lp, _ = _loop(tmp_path, fake)
    make_docx(lp.s.docs_dir / "Note.docx", TEXT)
    lp.tick()
    code = lp.db.one("SELECT code FROM documents")["code"]
    (lp.s.inbox_dir / f"REV-{code} v1 - Note.pdf").write_bytes((lp.vdir(code, 1) / "sent.pdf").read_bytes())
    lp.tick()
    lp.tick()
    assert lp.db.one("SELECT status FROM rounds")["status"] == "SANS_ANNOTATION" and fake.chats == []


def test_configuration(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text("AI_ENGINE=ollama\nOLLAMA_MODEL=minicpm-v:8b\nOLLAMA_URL=http://127.0.0.1:12345\n", encoding="utf-8")
    s = config.load(env_file=env, data_dir=tmp_path / "data", claude_code_path=str(tmp_path / "absent"))
    assert s.engine == "ollama" and s.ollama_model == "minicpm-v:8b"
    _, _, engine = build(s)
    assert isinstance(engine, VlmEngine) and engine.name == "Ollama (local) · minicpm-v:8b"
    assert engine.client.url == "http://127.0.0.1:12345" and engine.spec.name == "minicpm-v:8b"
    default = make_ollama_engine(_settings(tmp_path))
    assert default.spec.name == "qwen3-vl:8b"  # first enabled model of config/models.json
    assert IMAGE_RE.match("p3-P12.png") and not IMAGE_RE.match("../p3-P12.png")
