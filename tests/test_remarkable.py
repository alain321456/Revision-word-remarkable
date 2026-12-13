"""Copie de agent-taches/tests/test_remarkable.py (dépôt Personal-projects). reMarkable cloud: pairing stores the device token, upload sends the right headers, 401 renews the session (no network)."""
import base64
import json
from pathlib import Path

import pytest

httpx = pytest.importorskip("httpx")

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


def test_convert_refuses_other_formats(tmp_path: Path):
    from app import convert
    with pytest.raises(convert.ConvertError):
        convert.to_pdf(tmp_path / "a.bin", "a.txt", tmp_path / "cache")


def test_signature_images_are_noise():
    from app.ingest.attachments import is_noise
    assert is_noise("image001.png", "image/png", 40_000)                    # Outlook signature, no inline info
    assert is_noise("logo.jpg", "image/jpeg", 20_000, inline=True)          # embedded in the body
    assert not is_noise("capture.png", "image/png", 400_000, inline=True)   # pasted screenshot: kept
    assert not is_noise("photo.jpg", "image/jpeg", 30_000, inline=False)    # real attached picture
    assert is_noise("smime.p7s", "application/pkcs7-signature", 5_000)
    assert not is_noise("contrat.pdf", "application/pdf", 60_000)
