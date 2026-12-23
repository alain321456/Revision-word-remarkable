"""« Calque + Claude »: Claude reads the notes layer alone (never the document) and gives its opinion on the points the
code could not settle; the geometry stays the script's."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import script_read
from app.layer_read import LayerReader
from app.llm import prompts
from app.llm.claude import LLMError
from app.llm.schemas import InsertPage, Opinion, Opinions, Reading, Readings
from app.llm.switch import EngineSwitch
from app.script_read import Ink, read_page_script
from revision_helpers import needs_soffice
from test_revision_script import _tl, _zigzag, script_round


class FakeClaude:
    """Answers like Claude would; records every request (what leaves the PC)."""
    name = "Claude (essai)"

    def __init__(self, text_of=None, opinions=None):
        self.asked = []          # (system, request, labels, images)
        self.text_of = text_of   # box id -> text, decided by the test from the boxes drawn on the layer
        self.opinions = opinions or {}
        self.calls = 0

    def _ask(self, system, request, images, model):
        self.calls += 1
        self.asked.append((system, request, [lab for lab, _ in images], [img for _, img in images]))
        if model is Readings:
            ids = request.split(":", 1)[1].split(".")[0].replace(" ", "").split(",")
            return Readings(lectures=[Reading(id=i, texte=self.text_of(i), sur=True) for i in ids])
        if model is Opinions:
            return Opinions(avis=[Opinion(id=k, **v) for k, v in self.opinions.items()])
        raise AssertionError(model)

    def read_insert_page(self, img):
        return InsertPage()


@pytest.fixture
def boxes(monkeypatch):
    """The boxes script_read draws on the layer picture: {id: (x0, y0, x1, y1)} in points."""
    seen: dict = {}
    real = script_read.draw_layer

    def spy(inks, bxs, **kw):
        seen.update(dict(bxs))
        return real(inks, bxs, **kw)
    monkeypatch.setattr(script_read, "draw_layer", spy)
    return seen


@needs_soffice
def test_layer_round_reads_the_whole_layer_once(tmp_path: Path, boxes):
    def text_of(i):  # same groups as test_script_round, told apart by their width in points
        w = boxes[i][2] - boxes[i][0]
        return "M" if w < 11.6 else "fort" if w < 25.6 else "surtout chez l'adulte"
    fake = FakeClaude(text_of)
    lp, r = script_round(tmp_path, LayerReader(fake))
    assert r["status"] == "APPLIQUE", r["message"]
    plan = json.loads((lp.rdir(r["id"]) / "plan.json").read_text(encoding="utf-8"))
    assert plan["engine"] == "calque"
    kinds = sorted((e["type"], e.get("cible") or e.get("ancre"), e.get("texte", "")) for e in plan["edits"])
    assert kinds == sorted([("remplacer", "très", "fort"), ("supprimer", "de la membrane.", ""),
                            ("saut", "pendant la dépolarisation", ""), ("inserer", "ions est essentiel.", "surtout chez l'adulte"),
                            ("supprimer", "La", ""), ("remplacer", "myéline", "Myéline")]), kinds
    assert len(fake.asked) == 1  # one picture of the layer; nothing left to check → no second opinion
    system, request, labels, images = fake.asked[0]
    assert system == prompts.LAYER_SYSTEM and len(images) == 1 and "calque" in labels[0]
    assert "flèche 1 : départ = l'écriture H1 ; arrivée = le texte, après « ions est essentiel. »" in request  # the arrow, measured by the code
    assert "rature sur « très »" in request
    # the test bench measures it like the others (one call, three groups, nothing asked again)
    from app import bench
    row = bench.run(lp, r["id"], {"Calque + Claude": LayerReader(FakeClaude(text_of))}, None)[0]
    assert (row["calls"], row["images"], row["asked"], row["verify"], len(row["pred"])) == (1, 3, 0, 0, 5)


def test_second_opinion_settles_a_margin_note_and_is_checked():
    l1 = _tl("L1", 100, ["The", "trial", "will", "enrol", "adults."])
    l9 = _tl("L9", 400, ["Confidential", "budget", "line", "never", "touched."])
    # two notes in the margin, no arrow: the code cannot place them
    inks = [Ink("rouge", _zigzag(20, 60, 100)), Ink("rouge", _zigzag(20, 60, 160))]
    fake = FakeClaude(lambda i: "aged 18 to 65" if i == "H1" else "voir tableau",
                      {"P1": {"decision": "appliquer", "type": "inserer", "ligne": "L1", "ancre": "enrol adults.",
                              "position": "apres", "texte": "aged 18 to 65", "raison": "la note suit « adults »"},
                       "P2": {"decision": "appliquer", "type": "remplacer", "ligne": "L1", "cible": "not in the line",
                              "texte": "x"}})
    edits, marks = read_page_script(LayerReader(fake), inks, [l1, l9], 0, False)
    by_text = {e["texte"]: e for e in edits}
    ok = by_text["aged 18 to 65"]
    assert ok["type"] == "inserer" and ok["sur"] and ok["avis"] and ok["ancre"] == "enrol adults." and ok["ligne"] == "L1"
    kept = by_text["voir tableau"]
    assert kept["type"] == "a_verifier" and not kept["sur"] and "avis de Claude écarté (mots absents de la ligne)" in kept["raison"]
    assert [s for s, *_ in fake.asked] == [prompts.LAYER_SYSTEM, prompts.OPINION_SYSTEM]
    sent = " ".join(req for _, req, _, _ in fake.asked)
    assert "Confidential budget" not in sent  # only the lines next to a mark leave the PC, never the document
    assert all(img.mode == "RGB" for *_, imgs in fake.asked for img in imgs)


def test_second_opinion_failure_keeps_the_points():
    l1 = _tl("L1", 100, ["The", "trial", "will", "enrol", "adults."])

    class Down(FakeClaude):
        def _ask(self, system, request, images, model):
            if model is Opinions:
                raise LLMError("Claude est injoignable")
            return super()._ask(system, request, images, model)
    edits, _ = read_page_script(LayerReader(Down(lambda i: "note")), [Ink("rouge", _zigzag(20, 60, 100))], [l1], 0, False)
    assert [e["type"] for e in edits] == ["a_verifier"] and edits[0]["texte"] == "note"


def test_switch_layer_needs_claude(tmp_path):
    sw = EngineSwitch(FakeClaude(), object(), tmp_path / "e.json")
    sw.set("layer")
    r = sw.script_reader
    assert isinstance(r, LayerReader) and r.layer and sw.describe()["layer"] == "Calque + Claude"
    assert isinstance(sw.active, FakeClaude)  # typed corrections stay read by Claude
    none = EngineSwitch(None, object(), tmp_path / "f.json")
    none.set("layer")
    with pytest.raises(LLMError, match="Calque"):
        none.script_reader
