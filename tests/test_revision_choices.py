"""Points « À vérifier » with ready-made choices: as read, the other reading, the other place, « Ignorer »; one of them
is applied without the AI."""
from __future__ import annotations

import json
from pathlib import Path

from docx import Document

from app.apply import options_for
from app.docx_ops.textmodel import paragraph_texts
from revision_helpers import FakeClaude, draw, needs_soffice, word_box
from test_revision_loop import TEXT, _loop, make_docx

LINE = {"id": "L1", "page": 0, "para": 0, "start": 0, "end": 30, "text": "La myéline accélère la conduction"}


def labels(opts):
    return [o["label"] for o in opts]


def test_options_two_readings_and_other_text():
    e = {"type": "remplacer", "cible": "rapide", "texte": "lent", "autre": "lente", "sur": False, "line": LINE,
         "raison": "deux lectures du passage remplacé : « très rapide » ou « rapide »"}
    opts = options_for(e, e["raison"])
    assert labels(opts) == ["Remplacer « très rapide » par « lent »", "Remplacer « rapide » par « lent »",
                            "Remplacer « rapide » par « lente »", "Ignorer la marque"]
    assert all(x["sur"] and "autre" not in x for o in opts for x in o["edits"])
    assert opts[-1]["edits"] == []


def test_options_ambiguous_target_by_context():
    e = {"type": "supprimer", "cible": "la", "sur": True, "line": LINE}
    text = "La myéline accélère la conduction"
    opts = options_for(e, "« la » introuvable ou ambigu dans le paragraphe", None, text)
    assert len(opts) == 3 and "1ᵉ" in opts[0]["label"] and "2ᵉ" in opts[1]["label"]
    assert opts[1]["edits"][0]["contexte"].startswith("La myéline accélère la")


def test_options_note_and_renvoi():
    note = {"type": "a_verifier", "texte": "voir Smith 2020", "line": LINE, "sur": False}
    assert labels(options_for(note, "note dans la marge")) == [
        "Insérer « voir Smith 2020 » à la fin de la ligne", "En faire un commentaire Word : « voir Smith 2020 »",
        "Ignorer la marque"]
    ren = {"type": "renvoi", "numero": 2, "ancre": "conduction", "position": "apres", "line": LINE}
    opts = options_for(ren, "renvoi 2 : écriture incertaine", {"2": {"texte": "rapide [?]", "sur": False}})
    assert opts[0]["edits"][0]["type"] == "inserer" and opts[0]["edits"][0]["texte"] == "rapide"
    alt = {"type": "inserer", "texte": "très", "ancre": "La myéline", "position": "apres", "line": LINE, "sur": False,
           "choix": [{"edit": {"ancre": "La myéline", "position": "apres"}}, {"edit": {"ancre": "accélère", "position": "apres"}}]}
    assert labels(options_for(alt, "point estimé"))[:2] == ["Insérer « très » après « La myéline »",
                                                             "Insérer « très » après « accélère »"]


@needs_soffice
def test_choice_applied_without_ai(tmp_path: Path):
    def pages(lines, marks):  # Claude hesitates between two readings
        first = next(ln for ln in lines if "transport" in ln["text"])
        return [{"type": "remplacer", "marques": [marks[0]["id"]], "ligne": first["id"], "cible": "rapide",
                 "texte": "lent", "autre": "lente", "sur": False, "raison": "écriture peu lisible"}]
    claude = FakeClaude(pages)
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
    assert item["statut"] == "à vérifier"
    assert labels(item["options"]) == ["Remplacer « rapide » par « lent »", "Remplacer « rapide » par « lente »",
                                       "Ignorer la marque"]
    lp.set_choice(rid, 0, 1)
    assert lp.round_details(rid)["details"][0]["correction"]["label"] == "Remplacer « rapide » par « lente »"
    lp.claude = None  # a choice needs no AI
    lp.apply_corrections(rid)
    c = lp.round_details(rid)["details"][0]["correction"]
    assert c["status"] == "appliquée", c
    d = Document(str(master))
    assert paragraph_texts(d.element.body)[0] == "Le transport très lente des ions est essentiel."
    assert not [x for x in d.comments if x.text.startswith("⚠")]
    assert lp.db.one("SELECT version FROM documents")["version"] == 3
    res = json.loads((lp.rdir(lp.db.one("SELECT id FROM rounds WHERE file_name='Corrections'")["id"]) / "result.json")
                     .read_text(encoding="utf-8"))
    assert res["details"][0]["consigne"] == "Remplacer « rapide » par « lente »"
    lp.set_choice(rid, 0, -1)
    assert lp.round_details(rid)["details"][0]["correction"] is None


@needs_soffice
def test_choice_of_place_when_word_is_twice_on_the_line(tmp_path: Path):
    def pages(lines, marks):
        second = next(ln for ln in lines if "sodiques" in ln["text"])
        return [{"type": "supprimer", "marques": [marks[0]["id"]], "ligne": second["id"], "cible": "la"}]
    lp, _ = _loop(tmp_path, FakeClaude(pages))
    master = make_docx(lp.s.docs_dir / "Doc.docx", TEXT)
    lp.tick()
    code = lp.db.one("SELECT code FROM documents")["code"]
    v1 = lp.vdir(code, 1) / "sent.pdf"
    x0, y0, x1, y1 = word_box(v1, 0, "la", 1)
    draw(v1, lp.s.inbox_dir / f"REV-{code} v1.pdf", {0: [("rouge", [(x0, (y0 + y1) / 2), (x1, (y0 + y1) / 2)])]})
    lp.tick()
    lp.tick()
    rid = lp.db.one("SELECT id FROM rounds")["id"]
    item = lp.round_details(rid)["details"][0]
    assert "ambigu" in item["raison"] and len(item["options"]) == 3, item["options"]
    lp.set_choice(rid, 0, 1)  # the second « la »
    lp.apply_corrections(rid)
    assert lp.round_details(rid)["details"][0]["correction"]["status"] == "appliquée"
    assert paragraph_texts(Document(str(master)).element.body)[1] == \
        "Les canaux sodiques s'ouvrent pendant la dépolarisation de membrane."
