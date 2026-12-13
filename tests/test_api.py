"""API: session token, Host check, state, actions by code only, images by strict name (needs httpx for the test client)."""
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("httpx")
from starlette.testclient import TestClient  # noqa: E402

from app import config  # noqa: E402
from app.api import create_app  # noqa: E402
from app.main import build  # noqa: E402


@pytest.fixture()
def client(tmp_path: Path):
    s = config.load(env_file=tmp_path / "none.env", docs_dir=tmp_path / "docs", inbox_dir=tmp_path / "inbox",
                    data_dir=tmp_path / "data", auto_send_new=False)
    loop, worker, _ = build(s, uploader=lambda pdf, name: "test")
    app = create_app(s, loop, worker, "tok", None, allowed_hosts={"testserver"})
    (s.docs_dir / "a.docx").write_bytes(b"")
    return TestClient(app), worker


def test_token_and_host(client):
    c, _ = client
    assert c.get("/api/state").status_code == 401
    assert c.get("/api/state", headers={"X-Token": "tok"}).status_code == 200
    assert c.get("/api/state", headers={"X-Token": "tok", "Host": "evil"}).status_code == 403


def test_state_and_guards(client):
    c, worker = client
    h = {"X-Token": "tok"}
    st = c.get("/api/state", headers=h).json()
    assert st["unregistered"] == ["a.docx"] and st["documents"] == [] and st["paired"] is False
    assert c.post("/api/enroll", json={"name": "../x.docx"}, headers=h).status_code == 404
    assert c.post("/api/enroll", json={"name": "a.docx"}, headers=h).status_code == 200
    assert c.post("/api/documents/zzzz/open", headers=h).status_code == 404
    assert c.get("/api/rounds/1/image/..%2Fplan.json", headers=h).status_code == 404
