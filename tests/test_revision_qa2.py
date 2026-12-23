"""QA 2026-12-20, second part (Word revision): edit order, repeated word in a short paragraph, double reading, invalid AI
item, Zotero fields, opinion trace, blue margin note, moved passage format, French typography, verify comment match."""
import math

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app.apply import apply_plan, options_for, remove_verify_comment
from app.docx_ops import tracked as T
from app.docx_ops.textmodel import body_paragraphs, model, paragraph_texts
from app.interpret import merge_calls
from app.llm.schemas import PageEdits, Readings, first_json_object, validate_lenient
from app.script_read import Ink, read_page_script
from test_revision_qa import R, W, tl


def _apply(tmp_path, texts, edits, build=None):
    d = Document()
    for t in texts:
        d.add_paragraph(t)
    if build:
        build(d)
    src, dst = tmp_path / "src.docx", tmp_path / "dst.docx"
    d.save(str(src))
    paras = paragraph_texts(d.element.body)
    plan = []
    for k, e in enumerate(edits):
        e = {"marques": [f"M{k + 1}"], "page": 0, "sur": True, "position": "apres", **e}
        e.setdefault("line", {"para": e.pop("para", 0), "start": None, "end": None})
        e.setdefault("y0", 100.0 - k)
        plan.append(e)
    res = apply_plan(src, dst, paras, {"edits": plan}, "R", "2026-12-20T10:00:00Z", "Note", "AV")
    return res, Document(str(dst)), dst


def letters(color, x, y, n=4):
    """A handwritten word: small loops side by side."""
    return [Ink(color, [(x + 9 * k + 3 * math.cos(t / 6 * math.pi), y + 4 * math.sin(t / 6 * math.pi)) for t in range(13)])
            for k in range(n)]


def _text(doc, i=0):
    return model(body_paragraphs(doc.element.body)[i]).text


def test_insertion_anchor_with_a_word_struck_first(tmp_path):
    res, out, _ = _apply(tmp_path, ["Le chat noir dort profondément."], [
        {"type": "supprimer", "cible": "noir"},
        {"type": "inserer", "ancre": "chat noir dort", "texte": "encore", "y0": 50.0}])
    assert res.verify == 0 and res.applied == 2
    assert _text(out) == "Le chat dort encore profondément."


def test_repeated_word_in_a_short_paragraph_takes_the_chosen_one(tmp_path):
    text = "la la la"
    e = {"type": "supprimer", "cible": "la", "marques": ["M1"], "page": 0,
         "line": {"para": 0, "start": 0, "end": 8, "text": text}}
    opts = options_for(e, "« la » introuvable ou ambigu dans le paragraphe", {}, text)
    third = [o for o in opts if o["edits"] and o["edits"][0].get("occurrence") == [2, 3]]
    assert len(third) == 1
    res, out, _ = _apply(tmp_path, [text], [{**third[0]["edits"][0], "line": {"para": 0, "start": None, "end": None}}])
    assert res.applied == 1 and _text(out) == "la la"
    deleted = "".join(t.text for t in out.element.body.iter(qn("w:delText")))
    assert deleted.strip() == "la"
    runs = [r for r in body_paragraphs(out.element.body)[0].iter(qn("w:r"))]
    assert runs[-1].getparent().tag == qn("w:del")  # the last « la » was struck, not the first


def test_two_readings_of_one_insertion_merge():
    a = {"type": "inserer", "marques": ["M1", "M2"], "texte": "très vite", "ancre": "court", "call": 0, "sur": True, "page": 0, "own": 2}
    b = {"type": "inserer", "marques": ["M2", "M3"], "texte": "très", "ancre": "court", "call": 1, "sur": True, "page": 0, "own": 2}
    out = merge_calls([a, b])
    assert len(out) == 1 and out[0]["texte"] == "très vite"
    c = {**b, "texte": "trop", "page": 0}
    out = merge_calls([a, c])
    assert len(out) == 1 and out[0]["sur"] is False and "deux lectures" in out[0]["raison"]
    labels = [o["label"] for o in options_for({**out[0], "page": 0, "line": None}, "", {}, None)]
    assert any("très vite" in x for x in labels) and any("trop" in x for x in labels)


def test_one_invalid_item_does_not_lose_the_page():
    got = validate_lenient(PageEdits, {"edits": [
        {"type": "supprimer", "marques": ["M1"], "cible": "rapide"},
        {"type": "barrer", "marques": ["M2"], "cible": "lent"},
        {"type": "inserer", "texte": 3}]})
    assert [e.type for e in got.edits] == ["supprimer", "a_verifier"]
    assert got.edits[1].marques == ["M2"] and got.edits[1].sur is False
    r = validate_lenient(Readings, {"lectures": [{"id": "H1", "texte": "bien"}, {"texte": "sans id"}]})
    assert [x.id for x in r.lectures] == ["H1"]
    assert first_json_object('Voici : {"a": {"b": 1}} et {"c": 2} merci') == {"a": {"b": 1}}
    assert first_json_object('```json\n{"edits": []}\n```') == {"edits": []}


def test_invalid_transcription_keeps_the_strikes():
    from app.llm.claude import LLMError

    class Bad:
        def transcribe(self, images):
            raise LLMError("Réponse de Claude Code inexploitable : x")
    L = [tl("L1", 100, "Le transport des ions est rapide".split()), tl("L2", 140, "Deuxième ligne du texte".split())]
    b = W(L)[("L1", "rapide")]
    strike = Ink("rouge", [(b.x0 + 1, 105), (b.x1 - 1, 105.2)])
    note = letters("rouge", 130, 127)
    edits, _ = read_page_script(Bad(), [strike, *note], L, 0, False)
    assert any(e["type"] == "supprimer" and e["cible"] == "rapide" for e in edits)
    assert any(e["sur"] is False for e in edits if e["type"] != "supprimer")

    class Down:
        def transcribe(self, images):
            raise LLMError("Limite d'utilisation du forfait atteinte")
    try:
        read_page_script(Down(), [strike, *note], L, 0, False)
    except LLMError:
        pass
    else:
        raise AssertionError("no answer at all must fail the round")


def _zotero(d):
    p = d.paragraphs[0]

    def run(**kw):
        r = OxmlElement("w:r")
        for tag, val in kw.items():
            el = OxmlElement(f"w:{tag}")
            if tag == "fldChar":
                el.set(qn("w:fldCharType"), val)
            else:
                el.text = val
            r.append(el)
        p._p.append(r)
    run(fldChar="begin")
    run(instrText=' ADDIN ZOTERO_ITEM CSL_CITATION {"x":1} ')
    run(fldChar="separate")
    run(t="(Smith, 2020)")
    run(fldChar="end")
    r = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = " est cité."
    r.append(t)
    p._p.append(r)


def test_zotero_citation_insert_after_and_delete_whole(tmp_path):
    res, out, _ = _apply(tmp_path, ["Ce résultat "], [{"type": "inserer", "ancre": "2020)", "texte": "et al."}],
                         build=_zotero)
    assert res.applied == 1
    p = body_paragraphs(out.element.body)[0]
    ins = next(p.iter(qn("w:ins")))
    prev = ins.getprevious()
    assert prev.find(qn("w:fldChar")) is not None and prev.find(qn("w:fldChar")).get(qn("w:fldCharType")) == "end"
    res, out, _ = _apply(tmp_path, ["Ce résultat "], [{"type": "supprimer", "cible": "Smith"}], build=_zotero)
    assert res.applied == 1
    p = body_paragraphs(out.element.body)[0]
    assert list(p.iter(qn("w:instrText"))) == [] and len(list(p.iter(qn("w:delInstrText")))) == 1
    for r in p.iter(qn("w:r")):
        if r.find(qn("w:fldChar")) is not None:
            assert r.getparent().tag == qn("w:del")


def test_opinion_trace_kept_in_the_details(tmp_path):
    res, _, _ = _apply(tmp_path, ["Un texte assez rapide."], [
        {"type": "supprimer", "cible": "assez", "avis": True, "raison": "avis de Claude : rature nette",
         "avant": "supprimer « asse »"}])
    assert res.details[0]["statut"] == "appliqué"
    assert res.details[0]["avis"] == "avis de Claude : rature nette" and res.details[0]["avant"] == "supprimer « asse »"


def test_blue_margin_note_becomes_a_comment():
    L = [tl("L1", 100, "Le transport des ions est rapide".split())]
    edits, _ = read_page_script(R(("à sourcer", True)), letters("bleu", 400, 105), L, 0, False)
    assert edits[0]["type"] == "commentaire" and edits[0]["ligne"] == "L1" and edits[0]["texte"] == "à sourcer"
    edits, _ = read_page_script(R(("à sourcer", True)), letters("rouge", 400, 105), L, 0, False)
    assert edits[0]["type"] == "a_verifier"


def test_moved_passage_keeps_its_italic(tmp_path):
    def build(d):
        p = d.paragraphs[0]
        p.add_run("in vitro").italic = True
        p.add_run(" puis la fin.")
    res, out, _ = _apply(tmp_path, ["Essai "], [
        {"type": "deplacer", "cible": "in vitro", "dest_ancre": "fin", "dest_position": "apres"}], build=build)
    assert res.applied == 1
    p = body_paragraphs(out.element.body)[0]
    moved = [r for ins in p.iter(qn("w:ins")) for r in ins.iter(qn("w:r")) if "vitro" in "".join(t.text or "" for t in r.iter(qn("w:t")))]
    assert moved and moved[0].find(qn("w:rPr")) is not None and moved[0].find(qn("w:rPr")).find(qn("w:i")) is not None


def test_french_typography_of_new_text(tmp_path):
    res, out, _ = _apply(tmp_path, ["Résultat\u00a0: final Oui."], [
        {"type": "inserer", "ancre": "final", "texte": "négatif ?"}])
    assert _text(out) == "Résultat\u00a0: final négatif\u00a0? Oui."
    res, out, _ = _apply(tmp_path, ["Contributions de l’effet des fruits."], [
        {"type": "inserer", "ancre": "Contributions", "texte": "à l'analyse"}])
    assert _text(out) == "Contributions à l’analyse de l’effet des fruits."
    res, out, _ = _apply(tmp_path, ["Résultat : final Oui l'effet."], [
        {"type": "inserer", "ancre": "final", "texte": "négatif ?"}])
    assert _text(out) == "Résultat : final négatif ? Oui l'effet."  # the document's own habit is kept


def test_verify_comment_removed_by_exact_page_and_marks(tmp_path):
    d = Document()
    p = d.add_paragraph("Un texte.")
    for page in (12, 1):
        d.add_comment(p.runs, text=f"⚠ À vérifier — suppression, page {page} (M1) · raison", author="AV")
    path = tmp_path / "c.docx"
    d.save(str(path))
    assert remove_verify_comment(path, "", 1, ["M1"], "AV")
    left = [c.text for c in Document(str(path)).comments]
    assert len(left) == 1 and "page 12" in left[0]
    d = Document()
    p = d.add_paragraph("Un texte.")
    for m in ("M1", "M2"):
        d.add_comment(p.runs, text=f"⚠ À vérifier — insertion, page 1 ({m}) · x · image : p1-M1.png", author="AV")
    d.save(str(path))
    assert remove_verify_comment(path, "p1-M1.png", 1, ["M2"], "AV")
    left = [c.text for c in Document(str(path)).comments]
    assert len(left) == 1 and "(M1)" in left[0]


def test_struck_anchor_helper_kept_in_tracked():
    assert T.CITATION_RE.search("ADDIN EN.CITE <EndNote>")
