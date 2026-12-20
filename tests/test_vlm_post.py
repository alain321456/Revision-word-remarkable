"""s03_postprocess (lexicon, anchors, consistency, conflicts, warnings) and s04_apply_docx (tracked changes in a copy)."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

from docx import Document

from app.docx_ops.textmodel import paragraph_texts
from app.vlm import s03_postprocess as s03
from app.vlm import s04_apply_docx as s04
from app.vlm.__main__ import main
from app.vlm.contracts import (InsertPage, Manifest, ModelsConfig, OrphanMark, RawPrediction, RawSlice, Slice, SliceLine,
                               SliceMark, VlmAnswer, VlmOp)
from conftest import make_docx

CFG = ModelsConfig()
LEX = {"exact": {"UPE": "UPF"}, "terms": ["emulsifiers", "HEFI"]}
PARAS = ["Titre du chapitre",
         "Les aliments UPF contiennent des emulsifiers. Le chat dort sur le tapis rouge.",
         "Le potentiel d'action se propage le long de l'axone myélinisé. Le potentiel décroît ensuite."]


def _slice(para: int, colors=("rouge",), far=False) -> Slice:
    text = PARAS[para]
    half = len(text) // 2
    lines = [SliceLine(id="L1", start=0, end=half, y0=100, y1=112), SliceLine(id="L2", start=half, end=len(text), y0=114,
                                                                            y1=126)]
    marks = [SliceMark(id=f"M{k + 1}", color=c, box=(80, 115, 200, 124), far=far) for k, c in enumerate(colors)]
    return Slice(id=f"p1-P{para}", page=0, para=para, text=text, lines=lines, box=(0, 80, 600, 150),
                 target_box=(70, 100, 540, 126), marks=marks, image=f"slices/p1-P{para}.png")


def _op(s: Slice, **kw):
    return s03.clean_op(s, VlmOp(**kw), LEX, CFG)


def test_lexicon():
    assert s03.apply_lexicon("trop d'UPE et d'emulsifers", LEX, 0.85) == ("trop d'UPF et d'emulsifiers",
                                                                         ["UPE → UPF", "emulsifers → emulsifiers"])
    assert s03.apply_lexicon("le chat", LEX, 0.85) == ("le chat", [])


def test_target_exact_fuzzy_and_document_text_kept():
    s = _slice(1)
    o = _op(s, op="delete", target="rouge")
    assert o.status == "ok" and s.text[o.span[0]:o.span[1]] == "rouge"
    o = _op(s, op="replace", target="tapis rouqe", text="UPE")  # one letter misread
    assert o.status == "ok" and o.target == "tapis rouge" and o.text == "UPF"
    assert any("pris dans le document" in c for c in o.changes)
    o = _op(s, op="delete", target="dort sur le tapis rouge")  # punctuation not taken when the model did not write it
    assert s.text[o.span[1]] == "." and o.target == "dort sur le tapis rouge"
    assert _op(s, op="delete", target="girafe").status == "warning"
    assert _op(s, op="delete", target="tapls rouqe").status == "warning"  # two letters off: too far (fuzzy_min 0.85)


def test_ambiguous_target_resolved_by_the_ink():
    s = _slice(2)  # « Le potentiel » twice: once on L1, once on L2 (under the mark)
    o = _op(s, op="delete", target="Le potentiel")
    assert o.status == "ok" and o.span[0] > len(s.text) // 2
    s.marks[0].box = (80, 60, 200, 70)  # ink over no line: cannot choose
    assert "2 fois" in _op(s, op="delete", target="Le potentiel").reason


def test_consistency_rules():
    s = _slice(1)
    assert "confiance" in _op(s, op="delete", target="rouge", confidence=0.4).reason
    assert "illisible" in _op(s, op="replace", target="rouge", text="").reason
    assert "encre bleue" in _op(s, op="comment", target="rouge", text="?").reason
    assert "rouge ou noire" in _op(_slice(1, ("bleu",)), op="delete", target="rouge").reason
    assert _op(_slice(1, ("bleu",)), op="comment", target="", text="Source ?").status == "ok"  # whole paragraph
    assert _op(_slice(1, ("noir",)), op="insert_after", anchor="chat", text="noir").status == "ok"
    f = _op(s, op="flag_arrow", note="flèche vers ¶4")
    assert f.status == "warning" and f.reason == "flèche vers ¶4"


def _man(*slices, orphans=(), inserts=()) -> Manifest:
    return Manifest(document="d.docx", source_pdf="r.pdf", created="2026-12-20T00:00:00Z", slices=list(slices),
                    orphans=list(orphans), insert_pages=list(inserts), marks=3)


def _raw(**answers) -> RawPrediction:
    slices = []
    for sid, ops in answers.items():
        if ops is None:
            slices.append(RawSlice(slice_id=sid, error="réponse illisible"))
        else:
            slices.append(RawSlice(slice_id=sid, answer=VlmAnswer(ops=[VlmOp(**o) for o in ops])))
    return RawPrediction(model="qwen2.5vl:7b", prompt_sha256="x", started="t", slices=slices)


def test_conflicts_and_warnings_for_the_whole_round():
    s1, s2 = _slice(1), _slice(2, far=True)
    man = _man(s1, s2, _slice(0),
               orphans=[OrphanMark(page=0, mark=SliceMark(id="M9", color="noir", box=(1, 1, 2, 2)), image="slices/p1-M9.png")],
               inserts=[InsertPage(returned_index=1, after_page=0, image="slices/ajout-2.png")])
    raw = _raw(**{"p1-P1": [{"op": "delete", "target": "sur le tapis"}, {"op": "replace", "target": "tapis rouge",
                                                                         "text": "lit"}],
                  "p1-P2": []})
    raw.slices.append(RawSlice(slice_id="p1-P2", answer=VlmAnswer(), rejected=[{"op": {"op": "move"}, "reason": "op"}]))
    clean = s03.postprocess(man, raw, LEX, CFG)
    reasons = [(o.slice_id, o.op, o.reason) for o in clean.ops if o.status == "warning"]
    assert sum("conflit" in r for _, _, r in reasons) == 2
    assert ("p1-P2", "uncertain", "marque(s) M1 non interprétée(s)") in reasons
    assert any(r.startswith("opération hors format") for _, _, r in reasons)
    assert any(op == "flag_arrow" and sid == "p1-P2" for sid, op, _ in reasons)
    assert ("p1-P0", "uncertain", "paragraphe annoté non lu par le modèle") in reasons
    plan = s03.to_plan(man, clean)
    kinds = [e["type"] for e in plan["edits"]]
    assert kinds.count("a_verifier") >= 4 and "remplacer" in kinds
    assert any("hors du texte" in e["raison"] for e in plan["edits"])
    assert any("page ajoutée" in e["raison"] for e in plan["edits"])


def _ins_del_comments(path: Path) -> tuple[int, int, str]:
    with zipfile.ZipFile(path) as z:
        doc = z.read("word/document.xml").decode()
        comments = z.read("word/comments.xml").decode() if "word/comments.xml" in z.namelist() else ""
    return doc.count("<w:ins "), doc.count("<w:del "), comments


def test_end_to_end_cli_post_and_apply_on_a_copy(tmp_path: Path, capsys):
    src = make_docx(tmp_path / "Chapitre.docx", PARAS)
    before = src.read_bytes()
    run = tmp_path / "run"
    (run / "predictions").mkdir(parents=True)
    man = _man(_slice(1), _slice(2, ("rouge", "bleu")))
    man.version_dir = ""
    (run / "manifest.json").write_text(man.model_dump_json(), encoding="utf-8")
    raw = _raw(**{"p1-P1": [{"op": "replace", "target": "chat", "text": "chien"},
                            {"op": "insert_after", "anchor": "tapis", "text": "très"},
                            {"op": "delete", "target": "UPF"}],
                  "p1-P2": [{"op": "delete", "target": "Le potentiel", "confidence": 0.95},
                            {"op": "comment", "target": "axone myélinisé", "text": "Préciser la vitesse"},
                            {"op": "replace", "target": "décroît", "text": "?", "confidence": 0.3}]})
    (run / "predictions" / "raw_qwen2.5vl_7b.json").write_text(raw.model_dump_json(), encoding="utf-8")
    lex = tmp_path / "lex.json"
    lex.write_text(json.dumps(LEX), encoding="utf-8")
    assert main(["post", "--run", str(run), "--lexicon", str(lex)]) == 0
    assert "5 opération(s) applicables, 1 à vérifier" in capsys.readouterr().out  # « Le potentiel » x2: the one under the ink
    assert main(["apply", "--run", str(run), "--docx", str(src), "--out", str(tmp_path / "out")]) == 0
    out = tmp_path / "out" / "Chapitre_revise_qwen2.5vl_7b.docx"
    assert "4 modification(s), 1 commentaire(s), 1 à vérifier" in capsys.readouterr().out
    assert src.read_bytes() == before  # the source is never written
    ins, dels, comments = _ins_del_comments(out)
    assert ins == 2 and dels == 3
    with zipfile.ZipFile(out) as z:
        assert 'w:author="reMarkable-AI (qwen2.5vl:7b)"' in z.read("word/document.xml").decode()
    assert "Préciser la vitesse" in comments and "⚠ À vérifier" in comments and "confiance 0.30" in comments
    from app.docx_ops.display import make_display_copy  # accepted view = the corrected text
    make_display_copy(out, tmp_path / "accepted.docx", None, None, s04.VERIFY_AUTHOR)
    accepted = paragraph_texts(Document(str(tmp_path / "accepted.docx")).element.body)
    assert accepted[1] == "Les aliments contiennent des emulsifiers. Le chien dort sur le tapis très rouge."
    assert accepted[2] == "Le potentiel d'action se propage le long de l'axone myélinisé. décroît ensuite."
