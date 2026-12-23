"""Copie des tests de Revision-word-remarkable pour l'outil « reMarkable » (app/revision)."""
from __future__ import annotations

import json
from pathlib import Path

from docx import Document

from app import config
from app.db import Database
from app.docx_ops.textmodel import paragraph_texts
from app.loop import Loop
from app.pdf_ops import export
from revision_helpers import FakeClaude, draw, make_docx, needs_soffice, word_box

TEXT = ["Le transport très rapide des ions est essentiel.",
        "Les canaux sodiques s'ouvrent pendant la dépolarisation de la membrane.",
        "La myéline accélère la conduction saltatoire."]


def _settings(tmp: Path):
    return config.load(env_file=tmp / "none.env", docs_dir=tmp / "docs", inbox_dir=tmp / "inbox", data_dir=tmp / "data",
                       anthropic_api_key="x")


def _loop(tmp: Path, claude):
    s = _settings(tmp)
    sent = []
    lp = Loop(s, Database(s.db_path), claude, uploader=lambda pdf, name: sent.append((pdf, name)) or "test",
              exporter=lambda src, dst: export.to_pdf(src, dst, "libreoffice"))
    return lp, sent


def _pages(lines, marks):
    """Fake Claude: red mark on the first line = strike « très »; red mark further right = renvoi 1; blue = comment."""
    edits = []
    reds = sorted([m for m in marks if m["color"] == "rouge"], key=lambda m: m["x0"])
    blues = [m for m in marks if m["color"] == "bleu"]
    first = next(ln for ln in lines if "transport" in ln["text"])
    second = next(ln for ln in lines if "sodiques" in ln["text"])
    if reds:
        edits.append({"type": "supprimer", "marques": [reds[0]["id"]], "ligne": first["id"], "cible": "très"})
    if len(reds) > 1:
        edits.append({"type": "renvoi", "marques": [reds[1]["id"]], "ligne": first["id"], "ancre": "essentiel",
                      "position": "apres", "numero": 1})
    for b in blues:
        edits.append({"type": "commentaire", "marques": [b["id"]], "ligne": second["id"], "cible": "canaux sodiques",
                      "texte": "Préciser lesquels"})
    return edits


@needs_soffice
def test_full_round(tmp_path: Path):
    claude = FakeClaude(_pages, inserts={1: ", surtout dans les neurones myélinisés"})
    lp, sent = _loop(tmp_path, claude)
    make_docx(lp.s.docs_dir / "Chapitre 3.docx", TEXT)
    lp.tick()
    doc = lp.db.one("SELECT * FROM documents")
    code = doc["code"]
    assert doc["version"] == 1 and doc["status"] == "ENVOYE"
    assert sent[0][1] == f"REV-{code} v1 - Chapitre 3.pdf"
    v1 = lp.vdir(code, 1) / "sent.pdf"

    x0, y0, x1, y1 = word_box(v1, 0, "très")
    ex0, ey0, ex1, ey1 = word_box(v1, 0, "essentiel")
    cx0, cy0, cx1, cy1 = word_box(v1, 0, "canaux")
    mid = (y0 + y1) / 2
    strokes = {0: [("rouge", [(x0 - 1, mid), (x1 + 1, mid)]),                                       # strike « très »
                   ("rouge", [(ex1 + 6, ey0 - 2), (ex1 + 9, ey0 - 6), (ex1 + 9, ey1)]),             # « 1 » after essentiel
                   ("bleu", [(cx0, cy1 + 2), (cx1 + 40, cy1 + 2)])]}                                # blue underline
    added = {0: [("noir", [(80, 100), (300, 100)]), ("noir", [(80, 120), (260, 125)])]}             # handwriting page
    draw(v1, lp.s.inbox_dir / f"REV-{code} v1 - Chapitre 3.pdf", strokes, added)

    lp.tick()  # first sight: waits for the file to be stable
    assert lp.db.one("SELECT COUNT(*) n FROM rounds")["n"] == 0
    lp.tick()
    r = lp.db.one("SELECT * FROM rounds")
    assert r["status"] == "APPLIQUE", r["message"]
    assert (r["applied"], r["comments"], r["verify"]) == (2, 1, 0)

    master = Document(str(lp.s.docs_dir / "Chapitre 3.docx"))
    texts = paragraph_texts(master.element.body)
    assert texts[0] == "Le transport rapide des ions est essentiel, surtout dans les neurones myélinisés."
    xml = master.element.body.xml
    assert "<w:del " in xml and "<w:ins " in xml and 'w:author="Révision reMarkable"' in xml
    assert [(c.author, c.text) for c in master.comments] == [("Note", "Préciser lesquels")]
    assert any(p.name.startswith("Chapitre 3_") for p in (lp.s.data_dir / "backups" / "Chapitre 3").iterdir())
    assert (lp.s.inbox_dir / "traites" / f"REV-{code} v1 - Chapitre 3.pdf").exists()

    doc = lp.db.one("SELECT * FROM documents")
    assert doc["version"] == 2 and doc["status"] == "ENVOYE" and sent[-1][1].startswith(f"REV-{code} v2")
    display = Document(str(lp.vdir(code, 2) / "display.docx"))
    dx = display.element.body.xml
    assert "CFE4FF" in dx and "<w:del " not in dx and "commentReference" not in dx
    assert paragraph_texts(display.element.body) == texts
    calls = [c[0] for c in claude.calls]
    assert calls.count("insert") == 1


@needs_soffice
def test_clean_return_ends_loop(tmp_path: Path):
    lp, sent = _loop(tmp_path, FakeClaude(_pages))
    make_docx(lp.s.docs_dir / "Note.docx", TEXT)
    lp.tick()
    code = lp.db.one("SELECT code FROM documents")["code"]
    (lp.s.inbox_dir / f"REV-{code} v1 - Note.pdf").write_bytes((lp.vdir(code, 1) / "sent.pdf").read_bytes())
    lp.tick()
    lp.tick()
    assert lp.db.one("SELECT status FROM documents")["status"] == "TERMINE"
    assert lp.db.one("SELECT status FROM rounds")["status"] == "SANS_ANNOTATION"
    assert len(sent) == 1


@needs_soffice
def test_word_open_waits_then_applies(tmp_path: Path):
    lp, sent = _loop(tmp_path, FakeClaude(_pages))
    master = make_docx(lp.s.docs_dir / "Doc.docx", TEXT)
    lp.tick()
    code = lp.db.one("SELECT code FROM documents")["code"]
    v1 = lp.vdir(code, 1) / "sent.pdf"
    x0, y0, x1, y1 = word_box(v1, 0, "très")
    draw(v1, lp.s.inbox_dir / "piece-jointe.pdf", {0: [("rouge", [(x0, (y0 + y1) / 2), (x1, (y0 + y1) / 2)])]})
    owner = master.with_name("~$" + master.name[2:])
    owner.write_text("word")
    lp.tick()
    lp.tick()  # identified by the page footer (the file name has no code)
    assert lp.db.one("SELECT status FROM rounds")["status"] == "ATTENTE_WORD"
    assert lp.db.one("SELECT status FROM documents")["status"] == "ATTENTE_WORD"
    owner.unlink()
    lp.tick()
    assert lp.db.one("SELECT status FROM rounds")["status"] == "APPLIQUE"
    assert paragraph_texts(Document(str(master)).element.body)[0].startswith("Le transport rapide")


@needs_soffice
def test_ambiguous_target_becomes_verify_comment(tmp_path: Path):
    def pages(lines, marks):
        first = next(ln for ln in lines if "transport" in ln["text"])
        return [{"type": "supprimer", "marques": [marks[0]["id"]], "ligne": first["id"], "cible": "inexistant"}]
    lp, _ = _loop(tmp_path, FakeClaude(pages))
    master = make_docx(lp.s.docs_dir / "Doc.docx", TEXT)
    lp.tick()
    code = lp.db.one("SELECT code FROM documents")["code"]
    v1 = lp.vdir(code, 1) / "sent.pdf"
    x0, y0, x1, y1 = word_box(v1, 0, "rapide")
    draw(v1, lp.s.inbox_dir / f"REV-{code} v1.pdf", {0: [("rouge", [(x0, (y0 + y1) / 2), (x1, (y0 + y1) / 2)])]})
    lp.tick()
    lp.tick()
    r = lp.db.one("SELECT * FROM rounds")
    assert (r["applied"], r["verify"]) == (0, 1)
    d = Document(str(master))
    assert paragraph_texts(d.element.body) == TEXT  # nothing guessed
    assert d.comments and list(d.comments)[0].text.startswith("⚠ À vérifier")
    res = json.loads((lp.rdir(r["id"]) / "result.json").read_text(encoding="utf-8"))
    assert res["details"][0]["statut"] == "à vérifier"
    shown = Document(str(lp.vdir(code, 2) / "display.docx")).element.body.xml
    assert "FFD9B3" in shown and "commentReference" not in shown





@needs_soffice
def test_mark_claude_did_not_explain_is_checked_by_the_user(tmp_path: Path):
    lp, _ = _loop(tmp_path, FakeClaude(lambda lines, marks: []))
    make_docx(lp.s.docs_dir / "Doc.docx", TEXT)
    lp.tick()
    code = lp.db.one("SELECT code FROM documents")["code"]
    v1 = lp.vdir(code, 1) / "sent.pdf"
    x0, y0, x1, y1 = word_box(v1, 0, "myéline")
    draw(v1, lp.s.inbox_dir / f"REV-{code} v1.pdf", {0: [("bleu", [(x0, y1 + 2), (x1, y1 + 2)])]})
    lp.tick()
    lp.tick()
    r = lp.db.one("SELECT * FROM rounds")
    assert (r["applied"], r["comments"], r["verify"]) == (0, 0, 1)
    c = list(Document(str(lp.s.docs_dir / "Doc.docx")).comments)[0]
    assert "non interprétée" in c.text and "p1-M1.png" in c.text


def test_unreachable_return_folder_does_not_stop_the_agent(tmp_path: Path):
    blocker = tmp_path / "fichier"
    blocker.write_text("x")
    s = config.load(env_file=tmp_path / "none.env", docs_dir=tmp_path / "docs", inbox_dir=blocker / "En traitement",
                    data_dir=tmp_path / "data")
    lp = Loop(s, Database(s.db_path), None, uploader=lambda pdf, name: "test")
    assert "INBOX_DIR" in lp.inbox_error
    lp.scan_inbox()  # no exception


def test_pdf_without_code_is_left_alone(tmp_path: Path):
    s = config.load(env_file=tmp_path / "none.env", docs_dir=tmp_path / "docs", inbox_dir=tmp_path / "inbox",
                    data_dir=tmp_path / "data")
    lp = Loop(s, Database(s.db_path), None, uploader=lambda pdf, name: "test")
    other = s.inbox_dir / "Article.pdf"
    other.write_bytes(b"%PDF-1.4 pas une page de la boucle")
    lp.tick()
    lp.tick()
    lp.tick()
    assert other.exists() and not (s.inbox_dir / "erreurs").exists()


def test_root_upload_does_not_search_folders(tmp_path: Path, monkeypatch):
    pytest = __import__("pytest")
    pytest.importorskip("httpx")
    from app import remarkable
    calls = []
    monkeypatch.setattr(remarkable, "is_paired", lambda d: True)
    monkeypatch.setattr(remarkable, "upload", lambda d, pdf, name: calls.append(("root", name)) or "doc-1")
    monkeypatch.setattr(remarkable, "upload_to_folder", lambda *a: calls.append(("folder",)) or "id")
    s = config.load(env_file=tmp_path / "none.env", docs_dir=tmp_path / "docs", inbox_dir=tmp_path / "inbox",
                    data_dir=tmp_path / "data")
    lp = Loop(s, Database(s.db_path), None)
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF")
    assert lp._remarkable_upload(pdf, "REV-abcd v1 - X.pdf") == ("racine de « Mon reMarkable »", "doc-1")
    assert calls == [("root", "REV-abcd v1 - X.pdf")]


@needs_soffice
def test_user_corrections_applied_in_batch(tmp_path: Path):
    def pages(lines, marks):
        first = next(ln for ln in lines if "transport" in ln["text"])
        return [{"type": "supprimer", "marques": [marks[0]["id"]], "ligne": first["id"], "cible": "inexistant"}]

    def correct(lines, item, instruction):
        first = next(ln for ln in lines if "transport" in ln["text"])
        cible = "rapide" if "rapide" in instruction else "introuvable"
        return [{"type": "supprimer", "ligne": first["id"], "cible": cible}]
    claude = FakeClaude(pages, correct=correct)
    lp, sent = _loop(tmp_path, claude)
    master = make_docx(lp.s.docs_dir / "Doc.docx", TEXT)
    lp.tick()
    code = lp.db.one("SELECT code FROM documents")["code"]
    v1 = lp.vdir(code, 1) / "sent.pdf"
    x0, y0, x1, y1 = word_box(v1, 0, "rapide")
    draw(v1, lp.s.inbox_dir / f"REV-{code} v1.pdf", {0: [("rouge", [(x0, (y0 + y1) / 2), (x1, (y0 + y1) / 2)])]})
    lp.tick()
    lp.tick()
    rid = lp.db.one("SELECT id FROM rounds")["id"]
    item = lp.round_details(rid)["details"][0]
    assert item["statut"] == "à vérifier" and item["correction"] is None

    lp.set_correction(rid, 0, "c'est le mot introuvable")  # a correction that cannot be placed: nothing written
    lp.apply_corrections(rid)
    assert lp.round_details(rid)["details"][0]["correction"]["status"] == "échec"
    assert paragraph_texts(Document(str(master)).element.body) == TEXT

    lp.set_correction(rid, 0, "supprimer le mot rapide")
    lp.apply_corrections(rid)
    c = lp.round_details(rid)["details"][0]["correction"]
    assert c["status"] == "appliquée", c
    d = Document(str(master))
    assert paragraph_texts(d.element.body)[0] == "Le transport très des ions est essentiel."
    assert not [x for x in d.comments if x.text.startswith("⚠")]  # the « À vérifier » is gone
    new = lp.db.one("SELECT * FROM rounds WHERE file_name='Corrections'")
    assert new["status"] == "APPLIQUE" and new["applied"] == 1
    assert lp.db.one("SELECT version FROM documents")["version"] == 3 and sent[-1][1].startswith(f"REV-{code} v3")
    assert [x[0] for x in claude.calls].count("correction") == 2
