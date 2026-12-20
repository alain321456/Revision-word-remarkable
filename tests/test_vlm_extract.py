"""s01_extract: a real export (LibreOffice), pen strokes drawn like the tablet's → one slice per annotated paragraph."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image

from app import ink
from app.docx_ops.textmodel import paragraph_texts
from app.pdf_ops import export, pagemap, stamp
from app.pdf_ops.pagemap import Line
from app.vlm import s01_extract as s01
from app.vlm.__main__ import main
from app.vlm.contracts import Manifest
from conftest import draw, make_docx, needs_soffice, word_box
from docx import Document

PARAS = [f"Paragraphe {i}. " + "Le potentiel d'action se propage le long de l'axone myélinisé. " * (3 + i % 4)
         for i in range(30)]


def _version(tmp: Path) -> tuple[Path, list[str]]:
    vdir = tmp / "data" / "versions" / "a3f2" / "v1"
    vdir.mkdir(parents=True)
    docx = make_docx(tmp / "d.docx", PARAS)
    export.to_pdf(docx, vdir / "raw.pdf", "libreoffice")
    stamp.stamp(vdir / "raw.pdf", vdir / "sent.pdf", "a3f2", 1)
    paras = paragraph_texts(Document(str(docx)).element.body)
    (vdir / "paras.json").write_text(json.dumps(paras, ensure_ascii=False), encoding="utf-8")
    pagemap.save(pagemap.build(vdir / "sent.pdf", paras), vdir / "pagemap.json")
    return vdir, paras


@needs_soffice
def test_extract_slices_per_annotated_paragraph(tmp_path: Path):
    vdir, paras = _version(tmp_path)
    sent = vdir / "sent.pdf"
    x0, y0, x1, y1 = word_box(sent, 0, "Paragraphe", 1)   # « Paragraphe 1. » struck in red
    mid = (y0 + y1) / 2
    bx0, by0, bx1, by1 = word_box(sent, 0, "Paragraphe", 3)  # blue comment in the left margin of ¶3
    rdir = vdir / "retour-7"
    rdir.mkdir()
    draw(sent, rdir / "returned.pdf",
         {0: [("rouge", [(x0, mid), (x1, mid)]),
              ("bleu", [(12, by0 + 2), (40, by0 + 2), (40, by1)]),
              ("noir", [(200, 770), (260, 772)])]},          # footer area: no paragraph → orphan
         insert_after={0: [("noir", [(80, 100), (300, 100)])]})
    assert s01.latest_return(vdir) == rdir / "returned.pdf"

    run = tmp_path / "work" / "essai"
    assert main(["extract", "--run", str(run), "--version-dir", str(vdir)]) == 0
    man = Manifest.model_validate_json((run / "manifest.json").read_text(encoding="utf-8"))
    assert (man.code, man.version) == ("a3f2", 1)
    assert [s.para for s in man.slices] == [1, 3]
    red, blue = man.slices
    assert red.text == paras[1] and [m.color for m in red.marks] == ["rouge"]
    assert [m.color for m in blue.marks] == ["bleu"]
    assert red.lines[0].start == 0 and red.lines[-1].end == len(paras[1].rstrip())
    assert len(man.orphans) == 1 and man.orphans[0].mark.color == "noir"
    assert [p.after_page for p in man.insert_pages] == [0]
    # the slice holds the whole paragraph, its marks and the margin; the green frame is drawn
    for s in man.slices:
        img = Image.open(run / s.image).convert("RGB")
        assert abs(img.width - (s.box[2] - s.box[0]) * man.dpi / 72) < 3
        assert s.box[0] <= s.target_box[0] and s.box[3] >= s.target_box[3]
        a = np.asarray(img).astype(int)
        assert ((abs(a[..., 0] - ink.GUIDE[0]) < 30) & (a[..., 1] > 140) & (a[..., 2] < 120)).any()
    if (out := __import__("os").environ.get("VLM_SLICES_OUT")):  # look at the slices by eye
        __import__("shutil").copytree(run, out, dirs_exist_ok=True)
    assert blue.box[0] <= 12  # the margin note is inside the image
    assert (run / man.orphans[0].image).exists() and (run / man.insert_pages[0].image).exists()


@needs_soffice
def test_extract_without_ink_gives_empty_manifest(tmp_path: Path):
    vdir, _ = _version(tmp_path)
    man = s01.extract(vdir, vdir / "sent.pdf", "d.docx", tmp_path / "run")
    assert man.slices == [] and man.orphans == [] and man.marks == 0


def _line(i, para, y0, y1):
    return Line(f"L{i}", 0, 70, y0, 500, y1, "x", para, 0, 1)


def test_attach_overlap_margin_far_and_orphan():
    lines = [_line(1, 0, 100, 112), _line(2, 0, 114, 126), _line(3, 1, 140, 152), _line(4, None, 760, 770)]
    mk = lambda y0, y1: ink.Mark("M1", "rouge", 20, y0, 60, y1, 50)  # noqa: E731
    assert s01.attach(mk(115, 120), lines) == (0, False)
    assert s01.attach(mk(128, 132), lines) == (0, False)      # between lines: nearest
    assert s01.attach(mk(105, 150), lines)[1] is True          # crosses two paragraphs
    assert s01.attach(mk(700, 710), lines) == (None, False)    # far from the text
    assert s01.attach(mk(762, 768), lines) == (None, False)    # footer line (para None) is not text


def test_parse_version_dir():
    assert s01.parse_version_dir(Path("data/versions/a3f2/v12")) == ("a3f2", 12)


@needs_soffice
def test_whole_chain_pdf_to_word(tmp_path: Path, monkeypatch):
    """extract → infer (Ollama simulated) → post → apply: the red stroke becomes a tracked deletion, the blue note a
    comment, the footer mark and the added page « À vérifier »; the source Word is untouched."""
    import zipfile

    vdir, paras = _version(tmp_path)
    sent = vdir / "sent.pdf"
    x0, y0, x1, y1 = word_box(sent, 0, "Paragraphe", 1)
    bx0, by0, bx1, by1 = word_box(sent, 0, "Paragraphe", 3)
    draw(sent, tmp_path / "back.pdf", {0: [("rouge", [(x0, (y0 + y1) / 2), (x1, (y0 + y1) / 2)]),
                                           ("bleu", [(12, by0 + 2), (40, by0 + 2), (40, by1)]),
                                           ("noir", [(200, 770), (260, 772)])]},
         insert_after={0: [("noir", [(80, 100), (300, 100)])]})
    answers = {"Paragraphe 1.": '{"ops": [{"op": "delete", "target": "Paragraphe", "confidence": 0.9}]}',
               "Paragraphe 3.": '{"ops": [{"op": "comment", "target": "Paragraphe 3", "text": "Exemple ?"}]}'}

    def fake(method, url, body, timeout):
        if url.endswith("/api/tags"):
            return {"models": [{"name": "qwen2.5vl:7b"}]}
        if url.endswith("/api/ps"):
            return {"models": []}
        user = json.loads(body)["messages"][1]["content"]
        return {"message": {"content": next(v for k, v in answers.items() if f"«{k}" in user)}}
    monkeypatch.setattr("app.llm.ollama._http", fake)
    run, out = tmp_path / "run", tmp_path / "out"
    src = make_docx(tmp_path / "d.docx", PARAS)
    before = src.read_bytes()
    assert main(["extract", "--run", str(run), "--version-dir", str(vdir), "--pdf", str(tmp_path / "back.pdf")]) == 0
    assert main(["infer", "--run", str(run), "--model", "qwen2.5vl:7b"]) == 0
    assert main(["post", "--run", str(run)]) == 0
    assert main(["apply", "--run", str(run), "--docx", str(src), "--out", str(out)]) == 0
    res = json.loads((out / "d_revise_qwen2.5vl_7b.json").read_text(encoding="utf-8"))
    assert (res["applied"], res["comments"], res["verify"]) == (1, 1, 2)
    with zipfile.ZipFile(out / "d_revise_qwen2.5vl_7b.docx") as z:
        doc, comments = z.read("word/document.xml").decode(), z.read("word/comments.xml").decode()
    assert "<w:del " in doc and "Exemple ?" in comments and "hors du texte" in comments and "page ajoutée" in comments
    assert src.read_bytes() == before
