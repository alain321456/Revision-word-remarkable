"""Same as agent-taches/tests/test_remarkable.py (Personal-projects repository), without the two tests of
agent-taches modules (convert, ingest, daily_sheet). reMarkable cloud: pairing stores the device token, upload sends the right headers, 401 renews the session (no network)."""
import base64
import json
from pathlib import Path

import httpx
import pytest

from app import remarkable


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_pair_rejects_bad_code(tmp_path: Path):
    with pytest.raises(remarkable.RemarkableError):
        remarkable.pair(tmp_path, "abc")
    assert not remarkable.is_paired(tmp_path)


def test_pair_then_upload(tmp_path: Path):
    seen = []
    tokens = iter(["session-1", "session-2"])

    def handler(req: httpx.Request):
        seen.append(req)
        if req.url.path.endswith("/device/new"):
            body = json.loads(req.content)
            assert body["code"] == "abcdefgh" and body["deviceDesc"] == "desktop-windows" and body["deviceID"]
            return httpx.Response(200, text="device-token")
        if req.url.path.endswith("/user/new"):
            assert req.headers["Authorization"] == "Bearer device-token"
            return httpx.Response(200, text=next(tokens))
        if req.url.path == "/doc/v2/files":
            if req.headers["Authorization"] == "Bearer session-1":
                return httpx.Response(401)
            meta = json.loads(base64.b64decode(req.headers["rm-meta"]))
            assert meta == {"file_name": "Contrat été"}
            assert req.headers["Content-Type"] == "application/pdf" and req.content == b"%PDF-1.4"
            return httpx.Response(200, json={"docID": "doc-1", "hash": "h"})
        return httpx.Response(404)

    remarkable.unpair(tmp_path)
    c = _client(handler)
    remarkable.pair(tmp_path, "abcdefgh", client=c)
    assert remarkable.is_paired(tmp_path)
    f = tmp_path / "x.bin"
    f.write_bytes(b"%PDF-1.4")
    assert remarkable.upload(tmp_path, f, "Contrat été.pdf", client=c) == "doc-1"
    assert sum(r.url.path.endswith("/user/new") for r in seen) == 2  # 401 → session renewed once
    remarkable.unpair(tmp_path)
    assert not remarkable.is_paired(tmp_path)


def test_upload_refuses_other_types(tmp_path: Path):
    with pytest.raises(remarkable.RemarkableError):
        remarkable.upload(tmp_path, tmp_path / "a.docx", "a.docx")






class FakeCloud:
    """Sync API in memory: files by hash, root with its generation; `on_put_root` simulates a tablet that syncs meanwhile."""

    def __init__(self, schema: int):
        self.schema, self.files, self.root, self.gen, self.names, self.on_put_root = schema, {}, "", 1, [], None

    def handler(self, req: httpx.Request):
        path = req.url.path
        if path.endswith("/user/new"):
            return httpx.Response(200, text="session")
        if path == "/sync/v4/root":
            return httpx.Response(200, json={"hash": self.root, "generation": self.gen, "schemaVersion": self.schema})
        if path == "/sync/v3/root":
            if self.on_put_root:
                hook, self.on_put_root = self.on_put_root, None
                hook()
            body = json.loads(req.content)
            if body["generation"] != self.gen:
                return httpx.Response(400, text='{"message":"precondition failed"}')
            self.root, self.gen = body["hash"], self.gen + 1
            return httpx.Response(200, json={})
        h = path.rsplit("/", 1)[1]
        if req.method == "PUT":
            self.files[h] = req.content
            self.names.append(req.headers["rm-filename"])
            return httpx.Response(200)
        return httpx.Response(200, content=self.files[h]) if h in self.files else httpx.Response(404)


def _cloud(tmp_path: Path, schema: int):
    cloud = FakeCloud(schema)
    (tmp_path / "remarkable.json").write_text(json.dumps({"device_token": "d", "device_id": "x"}), encoding="utf-8")
    remarkable._sessions.clear() if hasattr(remarkable, "_sessions") else None
    s = remarkable._Sync(tmp_path, client=_client(cloud.handler))
    s.schema = schema
    cloud.root = s.put_index("root", [])[0]
    return cloud, s


def _files(s, doc_id):
    root, _ = s.root()
    entry = next(e for e in s.entries(root) if e[2] == doc_id)
    return {e[2]: s.get(e[0], e[2]) for e in s.entries(entry[0], doc_id)}


@pytest.mark.parametrize("schema", [3, 4])
def test_move_document_changes_only_the_folder(tmp_path: Path, schema: int):
    cloud, s = _cloud(tmp_path, schema)
    other = s.put_document("Autre", b"%PDF-autre", "pdf", "")
    doc = s.put_document("REV-abcd v1", b"%PDF-1", "pdf", "")
    folder = s.put_folder("Récents", "")
    before, before_other = _files(s, doc), _files(s, other)
    assert s.move_document(doc, folder) is True
    after = _files(s, doc)
    meta = f"{doc}.metadata"
    assert {k: v for k, v in after.items() if k != meta} == {k: v for k, v in before.items() if k != meta}
    a, b = json.loads(after[meta]), json.loads(before[meta])
    assert int(a.pop("lastModified")) >= int(b.pop("lastModified"))  # newer: the move wins over an older copy
    assert a == {**b, "parent": folder}
    assert _files(s, other) == before_other
    assert len(s.entries(s.root()[0])) == 3
    gen = cloud.gen
    assert s.move_document(doc, folder) is False and cloud.gen == gen  # already there: nothing written
    with pytest.raises(remarkable.RemarkableError):
        s.move_document("inconnu", folder)


@pytest.mark.parametrize("schema", [3, 4])
def test_move_document_keeps_strokes_synced_meanwhile(tmp_path: Path, schema: int):
    cloud, s = _cloud(tmp_path, schema)
    doc = s.put_document("REV-abcd v1", b"%PDF-1", "pdf", "")
    folder = s.put_folder("Récents", "")

    def tablet_syncs():  # the tablet adds a page of strokes between our reading and our writing
        root, _ = s.root()
        entries = s.entries(root)
        live = next(e for e in entries if e[2] == doc)
        new = s.put_index(doc, s.entries(live[0], doc) + [s.put_file(f"{doc}/page.rm", b"traits")])
        cloud.root, cloud.gen = s.put_index("root", [new if e is live else e for e in entries])[0], cloud.gen + 1
    cloud.on_put_root = tablet_syncs
    assert s.move_document(doc, folder) is True
    files = _files(s, doc)
    assert files[f"{doc}/page.rm"] == b"traits" and json.loads(files[f"{doc}.metadata"])["parent"] == folder


# ---- QA 2026-12-20: duplicate pages, uncertain upload, 412, folder in a trashed parent


def _cp_doc(s, cloud, pages):
    """Put a doc whose .content uses cPages; pages = [(pid, redir)]; each page gets a .rm"""
    doc = s.put_document("Agenda - x", b"%PDF-1", "pdf", "")
    root, _ = s.root(); entries = s.entries(root)
    live = next(e for e in entries if e[2] == doc)
    files = s.entries(live[0], doc)
    content = {"cPages": {"pages": [{"id": pid, "idx": {"timestamp": "1:2", "value": "ba"},
                                     **({"redir": {"timestamp": "1:2", "value": r}} if r is not None else {})}
                                    for pid, r in pages], "original": {"timestamp": "1:1", "value": 2}},
               "fileType": "pdf", "formatVersion": 2}
    new = [s.put_file(f[2], remarkable._js(content)) if f[2].endswith(".content") else f for f in files]
    new += [s.put_file(f"{doc}/{pid}.rm", b"strokes-" + pid.encode()) for pid, _ in pages]
    ne = s.put_index(doc, new)
    cloud.root, cloud.gen = s.put_index("root", [ne if e is live else e for e in entries])[0], cloud.gen + 1
    return doc




def test_upload_readtimeout_posts_once(tmp_path):
    (tmp_path / "remarkable.json").write_text(json.dumps({"device_token": "d"}))
    remarkable._session.clear()
    posts = []
    def h(req):
        if req.url.path.endswith("/user/new"):
            return httpx.Response(200, text="s")
        posts.append(req.url.host)
        if req.url.host.startswith("internal"):
            raise httpx.ReadTimeout("server accepted, reply lost", request=req)
        return httpx.Response(200, json={"docID": "x"})
    p = tmp_path / "a.pdf"; p.write_bytes(b"%PDF")
    with pytest.raises(remarkable.UncertainUpload):  # maybe on the tablet already: never posted a second time
        remarkable.upload(tmp_path, p, "a.pdf", client=_client(h))
    assert len(posts) == 1, posts


def test_412_is_conflict(tmp_path):
    cloud, s = _cloud(tmp_path, 3)
    n = {"c": 0}
    real = cloud.handler
    def h(req):
        if req.url.path == "/sync/v3/root" and n["c"] == 0:
            n["c"] += 1
            return httpx.Response(412, text="Precondition Failed")
        return real(req)
    s.c = _client(h)
    s.put_document("x", b"%PDF", "pdf", "")  # should retry


def test_cached_folder_under_trashed_parent(tmp_path):
    cloud, s = _cloud(tmp_path, 4)
    fid = s.folder_id("Récents/Agendas")
    rec = next(e[2] for e in s.entries(s.root()[0]) if s.meta(e[0], e[2]).get("visibleName") == "Récents")
    # user trashes « Récents » on the tablet
    root, _ = s.root(); entries = s.entries(root)
    live = next(e for e in entries if e[2] == rec)
    files = s.entries(live[0], rec)
    md = json.loads(next(s.get(f[0], f[2]) for f in files if f[2].endswith(".metadata")))
    md["parent"] = "trash"
    nf = [s.put_file(f[2], remarkable._js(md)) if f[2].endswith(".metadata") else f for f in files]
    ne = s.put_index(rec, nf)
    cloud.root, cloud.gen = s.put_index("root", [ne if e is live else e for e in entries])[0], cloud.gen + 1
    assert s.folder_id("Récents/Agendas") != fid, "still files into a folder whose parent is in the trash"
