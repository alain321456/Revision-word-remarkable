"""Word engine: accepted text, tracked changes that keep formatting, comments, display copy, paragraph alignment."""
from __future__ import annotations

from pathlib import Path

from docx import Document

from app.apply import map_paragraphs
from app.docx_ops import tracked as T
from app.docx_ops.display import make_display_copy
from app.docx_ops.textmodel import body_paragraphs, model, paragraph_texts, q


def _doc(tmp: Path) -> Path:
    d = Document()
    p = d.add_paragraph("Le transport ")
    r = p.add_run("très rapide")
    r.bold = True
    p.add_run(" des ions est essentiel.")
    d.add_paragraph("Deuxième paragraphe avec une phrase à déplacer ici.")
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 1).text = "Cellule"
    path = tmp / "a.docx"
    d.save(str(path))
    return path


def _rejected_text(p) -> str:
    """Text once every change is rejected: original text = runs outside w:ins + text of w:del."""
    out = []
    for el in p.iter(q("t"), q("delText")):
        anc = el.getparent().getparent()
        if anc is not None and anc.tag == q("ins"):
            continue
        out.append(el.text or "")
    return "".join(out)


def test_accepted_text_and_tables(tmp_path):
    d = Document(str(_doc(tmp_path)))
    assert paragraph_texts(d.element.body) == ["Le transport très rapide des ions est essentiel.",
                                              "Deuxième paragraphe avec une phrase à déplacer ici.", "", "Cellule"]


def test_tracked_operations_keep_original_and_formatting(tmp_path):
    path = _doc(tmp_path)
    d = Document(str(path))
    rev = T.Revisions.for_document(d, "Révision reMarkable", "2026-12-13T10:00:00Z")
    p = body_paragraphs(d.element.body)[0]
    T.delete(p, *T.locate(model(p).text, "très"), rev)
    T.replace(p, *T.locate(model(p).text, "rapide"), "progressif", rev)
    T.insert(p, T.locate(model(p).text, "ions")[1], "sodium", rev)
    assert model(p).text == "Le transport progressif des ions sodium est essentiel."
    assert _rejected_text(p) == "Le transport très rapide des ions est essentiel."
    new = [r for r in p.iter(q("r")) if r.getparent().tag == q("ins") and "progressif" in "".join(r.itertext())][0]
    assert new.find(q("rPr")).find(q("b")) is not None  # bold kept from the replaced word
    d.save(str(path))
    again = Document(str(path))
    assert paragraph_texts(again.element.body)[0] == "Le transport progressif des ions sodium est essentiel."


def test_spacing_of_insertions_and_deletions():
    assert T._spaced("bien", "s", " ") == " bien"
    assert T._spaced(", donc", "s", " ") == ", donc"
    assert T._spaced("très", " ", "r") == "très "
    assert T._widen_for_spaces("un très bon", 3, 7) == (3, 8)
    assert T._widen_for_spaces("très bon.", 5, 8) == (4, 8)


def test_locate_prefers_the_line_of_the_mark():
    text = "le canal ouvre le canal puis le canal ferme"
    assert T.locate(text, "canal") is None                       # three occurrences: ambiguous
    assert T.locate(text, "canal", (18, 30)) == (18, 23)          # the one on the marked line
    assert T.locate("l’excitation  du neurone", "l'excitation du") == (0, 16)  # both spaces


def test_own_insertion_deleted_in_same_round_disappears(tmp_path):
    d = Document(str(_doc(tmp_path)))
    rev = T.Revisions.for_document(d, "A", "2026-12-13T10:00:00Z")
    p = body_paragraphs(d.element.body)[1]
    T.insert(p, T.locate(model(p).text, "phrase")[1], "courte", rev)
    T.delete(p, *T.locate(model(p).text, "courte"), rev)
    assert model(p).text == "Deuxième paragraphe avec une phrase à déplacer ici."
    assert not any("".join(i.itertext()).strip() for i in p.iter(q("ins")))  # no trace of « courte »


def test_comment_and_display_copy(tmp_path):
    path = _doc(tmp_path)
    d = Document(str(path))
    rev = T.Revisions.for_document(d, "Révision reMarkable", "2026-12-13T10:00:00Z")
    p0, p1 = body_paragraphs(d.element.body)[:2]
    T.delete(p0, *T.locate(model(p0).text, "très"), rev)
    T.insert(p0, T.locate(model(p0).text, "ions")[1], "sodium", rev)
    assert T.comment(d, p1, *T.locate(model(p1).text, "phrase"), "Préciser", "Commentaire (reMarkable)")
    assert T.comment(d, p1, *T.locate(model(p1).text, "ici"), "⚠ À vérifier : flèche", "Agent révision")
    d.save(str(path))
    shown = tmp_path / "shown.docx"
    make_display_copy(path, shown, rev.author, rev.date, "Agent révision")
    s = Document(str(shown))
    xml = s.element.body.xml
    assert paragraph_texts(s.element.body) == paragraph_texts(Document(str(path)).element.body)
    assert "<w:del " not in xml and "<w:ins " not in xml and "commentRange" not in xml and "commentReference" not in xml
    assert xml.count('w:fill="FFF3B0"') >= 2 and 'w:fill="FFD9B3"' in xml
    # an older round (other date) is accepted without shading
    shown2 = tmp_path / "shown2.docx"
    make_display_copy(path, shown2, rev.author, "2020-01-01T00:00:00Z", "Agent révision")
    assert 'w:fill="FFF3B0"' not in Document(str(shown2)).element.body.xml


def test_user_changes_are_kept_and_mapped():
    sent = ["Titre", "Un paragraphe.", "Deux paragraphes.", "Fin."]
    now = ["Titre", "Un paragraphe.", "Nouveau paragraphe ajouté à la main.", "Deux paragraphes modifiés.", "Fin."]
    m = map_paragraphs(sent, now)
    assert m[0] == (0, True) and m[1] == (1, True) and m[3] == (4, True)
    assert 2 not in m or m[2] == (3, False)
