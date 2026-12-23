"""Copie des tests de Revision-word-remarkable pour l'outil « reMarkable » (app/revision)."""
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
    assert xml.count('w:fill="CFE4FF"') >= 2 and 'w:fill="FFD9B3"' in xml
    # an older round (other date) is accepted without shading
    shown2 = tmp_path / "shown2.docx"
    make_display_copy(path, shown2, rev.author, "2020-01-01T00:00:00Z", "Agent révision")
    assert 'w:fill="CFE4FF"' not in Document(str(shown2)).element.body.xml


def test_user_changes_are_kept_and_mapped():
    sent = ["Titre", "Un paragraphe.", "Deux paragraphes.", "Fin."]
    now = ["Titre", "Un paragraphe.", "Nouveau paragraphe ajouté à la main.", "Deux paragraphes modifiés.", "Fin."]
    m = map_paragraphs(sent, now)
    assert m[0] == (0, True) and m[1] == (1, True) and m[3] == (4, True)
    assert 2 not in m or m[2] == (3, False)


def _plan(tmp_path, texts, edits, build=None):
    """Apply edits on a document made of texts; returns (outcome, paragraphs of the result, path)."""
    from app.apply import apply_plan
    d = Document()
    for t in texts:
        d.add_paragraph(t)
    if build:
        build(d)
    src, dst = tmp_path / "src.docx", tmp_path / "dst.docx"
    d.save(str(src))
    base = {"marques": ["M1"], "page": 0, "sur": True, "position": "avant"}
    plan = {"edits": [{**base, **e, "line": {"para": e.get("para", 0), "start": None}, "y0": 100.0 * e.get("para", 0)}
                      for e in edits]}
    res = apply_plan(src, dst, paragraph_texts(d.element.body), plan, "R", "2026-12-16T10:00:00Z", "Note", "AV")
    return res, Document(str(dst))


TITLE = ("Contributions à l’étude de l’effet des polyphénols de petits fruits par spectrométrie de masse et par "
         "métabolomique non ciblée.")


def test_new_order_follows_the_arrows(tmp_path):
    res, d = _plan(tmp_path, [TITLE], [{
        "type": "reformuler", "cible": "des polyphénols de petits fruits par spectrométrie de masse et par métabolomique",
        "texte": "des par spectrométrie de masse et de petits fruits par métabolomique", "barres": ["polyphénols"]}])
    assert res.applied == 1, res.details
    p = body_paragraphs(d.element.body)[0]
    assert model(p).text == ("Contributions à l’étude de l’effet des par spectrométrie de masse et de petits fruits par "
                             "métabolomique non ciblée.")
    assert _rejected_text(p) == TITLE


def test_new_order_refused_when_a_word_is_lost_or_invented(tmp_path):
    lost = {"type": "reformuler", "cible": "de petits fruits par spectrométrie", "texte": "par spectrométrie de fruits"}
    made = {"type": "reformuler", "cible": "de petits fruits par spectrométrie", "texte": "par la spectrométrie de petits fruits"}
    for e, word in ((lost, "petits"), (made, "la")):
        res, d = _plan(tmp_path, [TITLE], [e])
        assert (res.applied, res.verify) == (0, 1) and word in str(res.details)
        assert paragraph_texts(d.element.body)[0] == TITLE
    res, _ = _plan(tmp_path, [TITLE], [{**made, "ajouts": ["la"]}])
    assert res.applied == 1  # written by hand: accepted


def test_new_paragraph_is_tracked_and_other_changes_still_apply(tmp_path):
    text = "Une première phrase. L’acuité de nos analyses est bonne."
    res, d = _plan(tmp_path, [text, "Suite."], [
        {"type": "saut", "ancre": "L’acuité"},
        {"type": "supprimer", "cible": "première"},
        {"type": "supprimer", "cible": "bonne"},
        {"type": "remplacer", "para": 1, "cible": "Suite", "texte": "Fin"}])
    assert res.applied == 4, res.details
    texts = [" ".join(t.split()) for t in paragraph_texts(d.element.body)]
    assert texts == ["Une phrase.", "L’acuité de nos analyses est.", "Fin."]
    first, second = body_paragraphs(d.element.body)[:2]
    assert first.find(q("pPr")).find(q("rPr")).find(q("ins")) is not None  # inserted paragraph mark = can be rejected
    rpr = second.find(q("pPr"))
    assert rpr is None or rpr.find(q("rPr")) is None or rpr.find(q("rPr")).find(q("ins")) is None


def test_new_paragraph_inside_an_insertion_and_at_the_edges(tmp_path):
    text = "Début du texte. Suite du texte."
    res, d = _plan(tmp_path, [text], [
        {"type": "inserer", "ancre": "Suite", "position": "avant", "texte": "Ajout."},
        {"type": "saut", "ancre": "Suite"},
        {"type": "saut", "ancre": "Début"}])
    assert (res.applied, res.verify) == (2, 1), res.details  # « Début » already starts the paragraph
    assert " ".join(" ".join(paragraph_texts(d.element.body)).split()) == "Début du texte. Ajout. Suite du texte."
    assert len(body_paragraphs(d.element.body)) == 2
    ids = [el.get(q("id")) for el in d.element.body.iter(q("ins"), q("del"))]
    assert len(ids) == len(set(ids))


def test_new_paragraph_keeps_the_section_at_the_end(tmp_path):
    from copy import deepcopy

    def section(d):
        ppr = d.paragraphs[0]._p.get_or_add_pPr()
        ppr.append(deepcopy(d.element.body.sectPr))
    res, d = _plan(tmp_path, ["Un texte. Deux textes."], [{"type": "saut", "ancre": "Deux"}], build=section)
    a, b = body_paragraphs(d.element.body)[:2]
    assert res.applied == 1 and a.find(q("pPr")).find(q("sectPr")) is None and b.find(q("pPr")).find(q("sectPr")) is not None


def test_full_stop_goes_against_the_word_before(tmp_path):
    res, d = _plan(tmp_path, ["des métabolites signifiants et à améliorer la capacité"], [
        {"type": "remplacer", "cible": "et à améliorer", "texte": ". Améliorer"}])
    assert res.applied == 1 and paragraph_texts(d.element.body)[0] == "des métabolites signifiants. Améliorer la capacité"


def test_passage_found_despite_a_changed_hyphen():
    text = "a high versus low exposure scenarios. The Low-exposure phase, then low exposure again"
    a, b = T.locate(text, "high versus low-exposure scenarios. The Low-exposure phase,")
    assert text[a:b] == "high versus low exposure scenarios. The Low-exposure phase,"
    assert T.locate(text, "low exposure phases") is None and T.locate(text, "exposure-phase") is None


def test_new_order_keeps_signs_numbers_and_formatting(tmp_path):
    text = "Le taux (p < 0,05) augmente de 5 % chez les rats."
    res, d = _plan(tmp_path, [text], [{"type": "reformuler", "cible": text, "texte": "Chez les rats le taux p 0 05 augmente de 5"}])
    assert (res.applied, res.verify) == (0, 1) and paragraph_texts(d.element.body)[0] == text
    # a hyphen and a comma badly copied by the AI are not corrections
    res, d = _plan(tmp_path, ["A low-exposure group, was tested first and then second."], [
        {"type": "reformuler", "cible": "low exposure group was tested first and then second",
         "texte": "low exposure group was tested second and then first"}])
    assert res.applied == 1 and paragraph_texts(d.element.body)[0] == "A low-exposure group, was tested second and then first."

    def italic(d):
        p = d.paragraphs[0]
        p.add_run("Escherichia coli").italic = True
        p.add_run(" est étudiée dans le lait cru.")
    res, d = _plan(tmp_path, ["La bactérie "], [
        {"type": "reformuler", "cible": "La bactérie Escherichia coli est étudiée dans le lait cru",
         "texte": "La bactérie est étudiée dans le lait cru Escherichia coli"}], build=italic)
    p = body_paragraphs(d.element.body)[0]
    assert model(p).text == "La bactérie est étudiée dans le lait cru Escherichia coli."
    runs = [r for r in p.iter(q("r")) if r.getparent().tag == q("ins")]
    moved = [(r.findtext(q("t")).strip(), r.find(f"{q('rPr')}/{q('i')}") is not None) for r in runs]
    assert [x for x in moved if x[0]] == [("Escherichia coli", True)]
    assert _rejected_text(p) == "La bactérie Escherichia coli est étudiée dans le lait cru."


def test_correction_still_placed_after_a_new_paragraph(tmp_path):
    from app.apply import apply_plan
    text = "Une phrase vraiment ici. Les résultats sont rapide."
    res, d = _plan(tmp_path, [text, "Suite."], [{"type": "saut", "ancre": "Les résultats"}])
    for k, (cible, texte) in enumerate((("rapide", "rapides"), ("vraiment", "bien"), ("Suite", "Fin"))):
        line = {"para": 1 if cible == "Suite" else 0, "start": 0, "end": 6 if cible == "Suite" else len(text)}
        plan = {"edits": [{"type": "remplacer", "marques": ["M1"], "page": 0, "cible": cible, "texte": texte, "line": line}]}
        res = apply_plan(tmp_path / "dst.docx", tmp_path / f"c{k}.docx", [text, "Suite."], plan, "R", "2026-12-16T11:00:00Z",
                         "Note", "AV", notes=False)
        assert res.applied == 1, res.details
        assert texte in " ".join(paragraph_texts(Document(str(tmp_path / f"c{k}.docx")).element.body))


def test_new_paragraph_default_side_duplicates_and_lost_anchor(tmp_path):
    from app.llm.schemas import Edit
    assert Edit(type="saut", ancre="x").position == "avant" and Edit(type="inserer", ancre="x").position == "apres"
    text = "Un texte ici. Deux textes là."
    res, d = _plan(tmp_path, [text], [{"type": "saut", "ancre": "Deux textes"}, {"type": "saut", "ancre": "Deux textes là"}])
    assert paragraph_texts(d.element.body) == ["Un texte ici. ", "Deux textes là."]


def test_new_paragraph_with_a_tracked_mark_of_the_user(tmp_path):
    from lxml import etree

    def tracked(d):
        ppr = d.paragraphs[0]._p.get_or_add_pPr()
        rpr = etree.SubElement(ppr, q("rPr"))
        etree.SubElement(rpr, q("del")).attrib.update({q("id"): "7", q("author"): "U", q("date"): "2026-12-01T00:00:00Z"})
    res, d = _plan(tmp_path, ["Un texte. Deux textes. Trois textes."],
                   [{"type": "saut", "ancre": "Deux"}, {"type": "saut", "ancre": "Trois"}], build=tracked)
    marks = [[etree.QName(x).localname for x in p.find(q("pPr")).find(q("rPr"))] for p in body_paragraphs(d.element.body)]
    assert marks == [["ins"], ["ins"], ["del"]]


def test_passage_with_its_brackets(tmp_path):
    for text, cible, after in (("Un “low-exposure scenario” ici.", "“low exposure scenario”", "Un ici."),
                               ("Texte (voir, la figure 2) et suite.", "(voir la figure 2)", "Texte et suite.")):
        res, d = _plan(tmp_path, [text], [{"type": "supprimer", "cible": cible}])
        assert paragraph_texts(d.element.body)[0] == after


def test_paragraph_cut_before_or_after_the_sending(tmp_path):
    from app.apply import apply_plan
    text = "Le taux est élevé au début. Ensuite le taux baisse rapidement."
    _plan(tmp_path, [text], [{"type": "saut", "ancre": "Ensuite"}])

    def correct(sent, para, cible, window):
        line = {"para": para, "start": window[0], "end": window[1]}
        plan = {"edits": [{"type": "supprimer", "marques": ["M1"], "page": 0, "cible": cible, "texte": "", "line": line}]}
        res = apply_plan(tmp_path / "dst.docx", tmp_path / "c.docx", sent, plan, "R", "2026-12-16T11:00:00Z", "Note", "AV",
                         notes=False)
        return res.applied, paragraph_texts(Document(str(tmp_path / "c.docx")).element.body)
    halves = ["Le taux est élevé au début. ", "Ensuite le taux baisse rapidement."]
    assert correct([text], 0, "taux", (10, 45)) == (1, [halves[0], "Ensuite le baisse rapidement."])  # the one of the line
    assert correct([text], 0, "taux", (None, None))[0] == 0  # ambiguous: never the first one by default
    # next version: it was sent with its two paragraphs
    assert correct(halves, 0, "élevé", (0, 28)) == (1, ["Le taux est au début. ", halves[1]])
    assert correct(halves, 1, "rapidement", (0, 34)) == (1, [halves[0], "Ensuite le taux baisse."])


def test_new_order_moves_a_bracket_and_never_loses_a_range(tmp_path):
    res, d = _plan(tmp_path, ["Les résultats (hommes et) femmes sont ici présentés."], [
        {"type": "reformuler", "cible": "Les résultats (hommes et) femmes sont ici présentés",
         "texte": "Les résultats (hommes et femmes) sont présentés ici"}])
    assert res.applied == 1
    assert paragraph_texts(d.element.body)[0] == "Les résultats (hommes et femmes) sont présentés ici."
    res, d = _plan(tmp_path, ["Les valeurs vont de 10–20 mg chez les hommes à plus."], [
        {"type": "reformuler", "cible": "de 10–20 mg chez les hommes", "texte": "chez les hommes de 10 20 mg"}])
    assert (res.applied, res.verify) == (0, 1)
