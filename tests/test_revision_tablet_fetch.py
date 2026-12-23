"""Copie des tests de Revision-word-remarkable pour l'outil « reMarkable » (app/revision)."""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest
from docx import Document

from app import config, tablet_fetch as tf
from app.db import Database
from app.docx_ops.textmodel import paragraph_texts
from app.loop import Loop
from app.pdf_ops import export
from revision_helpers import FakeClaude, make_docx, needs_soffice, word_box
from test_revision_loop import TEXT, _pages


def test_page_order_both_formats():
    v2 = {"cPages": {"pages": [{"id": "a", "redir": {"value": 0}}, {"id": "new"},
                               {"id": "gone", "redir": {"value": 1}, "deleted": {"value": 1}},
                               {"id": "b", "redir": {"value": 1}}]}}
    assert tf.page_order(v2) == [("a", 0), ("new", None), ("b", 1)]
    v1 = {"pages": ["a", "new", "b"], "redirectionPageMap": [0, -1, 1]}
    assert tf.page_order(v1) == [("a", 0), ("new", None), ("b", 1)]


def test_geometry_round_trip_and_fit():
    for w, h in ((612, 792), (595, 842)):
        x, y = tf.from_pdf_points(100, 200, w, h)
        px, py = tf.to_pdf_points(x, y, w, h)
        assert abs(px - 100) < 1e-6 and abs(py - 200) < 1e-6
    # a letter page fills the width of the screen: its left and right edges are the edges of the screen
    assert abs(tf.to_pdf_points(-702, 0, 612, 792)[0]) < 1e-6 and abs(tf.to_pdf_points(702, 0, 612, 792)[0] - 612) < 1e-6


class FakeSync:
    """Cloud with one document: files by name, strokes encoded as JSON in the .rm (strokes_from_rm is replaced)."""

    def __init__(self, doc_id: str, content: dict, strokes: dict[str, list]):
        self.files = {f"{doc_id}.content": json.dumps(content).encode()}
        self.files.update({f"{doc_id}/{pid}.rm": json.dumps(s).encode() for pid, s in strokes.items()})
        self.doc_id = doc_id

    def root(self):
        return "r" * 64, 1

    def entries(self, h, index_id="root"):
        if index_id == "root":
            return [["d" * 64, "0", self.doc_id, "3", "10"]]
        return [[f"{abs(hash(n)):064x}"[:64], "0", n, "0", "1"] for n in self.files]

    def get(self, h, name=""):
        return self.files[name]


@pytest.fixture()
def fake_remarkable(monkeypatch):
    if "httpx" not in sys.modules:
        try:
            import httpx  # noqa: F401
        except ImportError:
            fake = types.ModuleType("httpx")
            fake.Client = object
            fake.HTTPError = Exception
            fake.Response = object
            monkeypatch.setitem(sys.modules, "httpx", fake)
    monkeypatch.setattr(tf, "strokes_from_rm",
                        lambda data: [tf.Stroke(c, [tuple(p) for p in pts]) for c, pts in json.loads(data)])


@needs_soffice
def test_round_from_the_tablet(tmp_path: Path, fake_remarkable):
    s = config.load(env_file=tmp_path / "none.env", docs_dir=tmp_path / "docs", inbox_dir=tmp_path / "inbox",
                    data_dir=tmp_path / "data")
    claude = FakeClaude(_pages, inserts={1: ", surtout dans les neurones myélinisés"})
    lp = Loop(s, Database(s.db_path), claude, uploader=lambda pdf, name: ("test", "doc-1"),
              exporter=lambda src, dst: export.to_pdf(src, dst, "libreoffice"))
    master = make_docx(s.docs_dir / "Chapitre.docx", TEXT)
    lp.tick()
    code = lp.db.one("SELECT code FROM documents")["code"]
    assert lp.db.one("SELECT rm_id FROM versions")["rm_id"] == "doc-1"
    sent = lp.vdir(code, 1) / "sent.pdf"
    w, h = 612.0, 792.0

    def rm(points):
        return [list(tf.from_pdf_points(x, y, w, h)) for x, y in points]
    x0, y0, x1, y1 = word_box(sent, 0, "très")
    ex0, ey0, ex1, ey1 = word_box(sent, 0, "essentiel")
    cx0, cy0, cx1, cy1 = word_box(sent, 0, "canaux")
    mid = (y0 + y1) / 2
    content = {"cPages": {"pages": [{"id": "p1", "redir": {"value": 0}}, {"id": "added"}]}}

    # nothing written yet: no round, a message
    empty = FakeSync("doc-1", content, {})
    assert lp.fetch_from_tablet(code, sync=empty) is None
    assert "Aucune annotation" in lp.db.one("SELECT message FROM documents")["message"]

    cloud = FakeSync("doc-1", content, {
        "p1": [["rouge", rm([(x0 - 1, mid), (x1 + 1, mid)])],
               ["rouge", rm([(ex1 + 6, ey0 - 2), (ex1 + 9, ey0 - 6), (ex1 + 9, ey1)])],
               ["bleu", rm([(cx0, cy1 + 2), (cx1 + 40, cy1 + 2)])]],
        "added": [["noir", rm([(80, 100), (300, 100)])]]})
    moves = []
    cloud.folder_id = lambda name: f"dossier {name}"
    cloud.move_document = lambda doc, parent: moves.append((doc, parent)) or True
    lp.s.done_folder = "Récents"
    rid = lp.fetch_from_tablet(code, sync=cloud)
    r = lp.db.one("SELECT * FROM rounds WHERE id=?", rid)
    assert r["status"] == "APPLIQUE", r["message"]
    assert moves == [("doc-1", "dossier Récents")]
    assert (r["applied"], r["comments"], r["verify"]) == (2, 1, 0)
    assert paragraph_texts(Document(str(master)).element.body)[0] == \
        "Le transport rapide des ions est essentiel, surtout dans les neurones myélinisés."
    assert lp.db.one("SELECT version FROM documents")["version"] == 2

    # the same version cannot be applied twice
    lp.db.query("SELECT 1")
    with lp.db.tx() as c:
        c.execute("UPDATE documents SET version=1")
    assert lp.fetch_from_tablet(code, sync=cloud) is None
    assert "déjà été traitée" in lp.db.one("SELECT message FROM documents")["message"]


def test_find_document_by_pdf_size_without_reading_names():
    class Cloud:
        def __init__(self):
            self.docs = {f"d{i}": 50_000 + i * 997 for i in range(300)}  # id → size of its pdf
            self.opened, self.named = 0, 0

        def root(self):
            return "r" * 64, 1

        def entries(self, h, index_id="root"):
            if index_id == "root":
                return [["h" * 64, "0", d, "4", str(sz + 3000)] for d, sz in self.docs.items()]
            self.opened += 1
            return [["x" * 64, "0", f"{index_id}.pdf", "0", str(self.docs[index_id])],
                    ["y" * 64, "0", f"{index_id}.metadata", "0", "300"]]

        def meta(self, h, eid):
            self.named += 1
            return {"type": "DocumentType", "visibleName": "autre"}

        def save_cache(self):
            pass

    c = Cloud()
    target = c.docs["d217"]
    assert tf.find_document(c, "REV-abcd v2 - Doc", target) == "d217"
    assert c.opened <= 24 and c.named == 0


def test_calibration_solves_scale_and_offset(tmp_path):
    w, h = 612.0, 792.0
    # a tablet whose grid differs from the default one: x' = 2.4·x + 800, y' = 2.5·y + 30 (reMarkable units)
    def rm(px, py):
        return (px * 2.4 - 800, py * 2.5 + 30)
    strokes = []
    for fx, fy in tf.TARGETS:
        cx, cy = fx * w, fy * h
        circle = [rm(cx + 4 * dx, cy + 4 * dy) for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1))]
        strokes.append(tf.Stroke("noir", circle))
    cal = tf.solve_calibration(strokes, w, h)
    to_pt = tf.mapper(w, h, 1404, 1872, {tf.size_key(w, h): cal})
    px, py = to_pt(*rm(300, 400))
    assert abs(px - 300) < 0.01 and abs(py - 400) < 0.01 and cal["err"] < 0.1
    tf.make_calibration_pdf(tmp_path / "c.pdf")
    from pypdf import PdfReader
    assert len(PdfReader(str(tmp_path / "c.pdf")).pages) == 2


def test_calibration_read_from_cloud(tmp_path, fake_remarkable):
    s = config.load(env_file=tmp_path / "none.env", docs_dir=tmp_path / "docs", inbox_dir=tmp_path / "inbox",
                    data_dir=tmp_path / "data")
    lp = Loop(s, Database(s.db_path), None, uploader=lambda pdf, name: "test")
    lp._save_calibration({"pending": "cal-1"})
    w, h = tf.CALIB_SIZES[0]
    rounds = [[["noir", [[fx * w * 2.3 - 700 + dx, fy * h * 2.3 + dy] for dx, dy in ((3, 0), (0, 3), (-3, 0), (0, -3))]]
               for fx, fy in tf.TARGETS]]
    cloud = FakeSync("cal-1", {"cPages": {"pages": [{"id": "a", "redir": {"value": 0}}, {"id": "b", "redir": {"value": 1}}]}},
                     {"a": rounds[0]})
    lp.calibration_read(sync=cloud)
    cal = lp.calibration()
    assert "Letter" in cal["message"] and list(cal["sizes"]) == ["612x792"]


def test_failed_move_never_stops_the_revision(tmp_path):
    s = config.load(env_file=tmp_path / "none.env", docs_dir=tmp_path / "docs", inbox_dir=tmp_path / "inbox",
                    data_dir=tmp_path / "data")
    lp = Loop(s, Database(s.db_path), FakeClaude(_pages), uploader=lambda pdf, name: ("test", "doc-1"))

    class Broken:
        def folder_id(self, name):
            raise RuntimeError("nuage fermé")

        def move_document(self, doc, parent):
            return True
    assert lp._move_fetched(Broken(), "doc-1", "REV") == ""  # no folder set: the tablet is not touched
    s.done_folder = "Récents"
    assert "nuage fermé" in lp._move_fetched(Broken(), "doc-1", "REV")
