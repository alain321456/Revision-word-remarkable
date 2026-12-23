"""HTTP API (Starlette) + static UI. Bound to 127.0.0.1; session token (header X-Token, ?t= or cookie) and Host check.
No arbitrary path is ever received: documents are named by their code, images by a strict pattern inside a round folder."""
from __future__ import annotations

import os
import re
import secrets
import subprocess
import sys
import time

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

COOKIE = "rw_token"
IMAGE_RE = re.compile(r"^(p\d+-(M\d+|page)|ajout-\d+)\.png$")


class Guard(BaseHTTPMiddleware):
    def __init__(self, app, token: str, allowed_hosts: set[str] | None):
        super().__init__(app)
        self.token, self.allowed_hosts = token, allowed_hosts

    async def dispatch(self, request: Request, call_next):
        if self.allowed_hosts is not None and request.headers.get("host", "") not in self.allowed_hosts:
            return PlainTextResponse("Hôte refusé", status_code=403)
        given = request.headers.get("x-token") or request.query_params.get("t") or request.cookies.get(COOKIE) or ""
        if not secrets.compare_digest(given, self.token):
            return PlainTextResponse("Jeton de session manquant : relancez l'application", status_code=401)
        response = await call_next(request)
        if request.query_params.get("t") and request.url.path == "/":
            response.set_cookie(COOKIE, self.token, httponly=True, samesite="strict")
        return response


def _open(path) -> None:
    if sys.platform == "win32":
        os.startfile(str(path))  # noqa: S606 — a file of DOCS_DIR, resolved from the registry
    else:  # pragma: no cover
        subprocess.Popen(["xdg-open", str(path)])


def create_app(settings, loop, worker, token: str, claude=None, allowed_hosts=None, on_quit=None) -> Starlette:
    from . import remarkable
    db = loop.db
    ui = {"heartbeat": time.monotonic()}

    def doc_or_404(code: str):
        d = db.one("SELECT * FROM documents WHERE code=?", code)
        if d is None:
            raise LookupError
        return d

    async def state(request: Request):
        ui["heartbeat"] = time.monotonic()
        docs = []
        for d in db.query("SELECT * FROM documents ORDER BY updated_at DESC"):
            rounds = [dict(r) for r in db.query("SELECT id, n, file_name, status, message, marks, applied, comments, "
                                                "verify, received_at, applied_at FROM rounds WHERE code=? "
                                                "AND status != 'REMPLACE' ORDER BY id DESC", d["code"])]
            docs.append({**dict(d), "rounds": rounds,
                         "present": (settings.docs_dir / d["docx_name"]).exists()})
        return JSONResponse({
            "documents": docs, "unregistered": loop.unregistered(), "auto_send": settings.auto_send_new,
            "paired": remarkable.is_paired(settings.remarkable_dir), "connect_url": remarkable.CONNECT_URL,
            "claude": getattr(claude, "name", "") if claude else "",
            "engine": claude.describe() if hasattr(claude, "describe") else None, "docs_dir": str(settings.docs_dir), "inbox_dir": str(settings.inbox_dir),
            "folder": settings.remarkable_folder, "busy": worker.busy(), "error": loop.inbox_error or worker.last_error,
            "changes": db.change_counter(),
            "calibration": {"message": loop.calibration().get("message", ""),
                            "sizes": sorted(loop.calibration().get("sizes", {}))},
        })

    async def action(request: Request):
        code, what = request.path_params["code"], request.path_params["what"]
        try:
            d = doc_or_404(code)
        except LookupError:
            return JSONResponse({"error": "Document inconnu"}, status_code=404)
        if what == "open":
            path = settings.docs_dir / d["docx_name"]
            if not path.exists():
                return JSONResponse({"error": "Fichier Word introuvable"}, status_code=404)
            _open(path)
        elif what == "resend":  # new version from the Word as it is now (e.g. after edits by hand)
            worker.submit(lambda: loop.send_version(code))
        elif what == "upload":
            worker.submit(lambda: loop.upload_version(code, d["version"]))
        elif what == "fetch":  # « Récupérer de la tablette »: only on click
            worker.submit(lambda: loop.fetch_from_tablet(code))
        elif what == "finish":
            worker.submit(lambda: loop.finish(code))
        elif what == "archive":  # put away, as in agent-taches (the Word stays in the folder)
            loop.archive(code, True)
        elif what == "unarchive":
            loop.archive(code, False)
        else:
            return JSONResponse({"error": "Action inconnue"}, status_code=400)
        return JSONResponse({"ok": True})

    async def enroll(request: Request):
        body = await request.json()
        name = str(body.get("name", ""))
        if name not in loop.unregistered():
            return JSONResponse({"error": "Fichier inconnu"}, status_code=404)
        worker.submit(lambda: loop.enroll(name))
        return JSONResponse({"ok": True})

    def round_or_none(request: Request) -> int | None:
        rid = int(request.path_params["rid"])
        return rid if db.one("SELECT 1 FROM rounds WHERE id=?", rid) else None

    async def round_detail(request: Request):
        rid = round_or_none(request)
        if rid is None:
            return JSONResponse({"error": "Tour inconnu"}, status_code=404)
        return JSONResponse(loop.round_details(rid))  # details + ready-made choices + corrections of each point

    async def engine(request: Request):
        """Who reads the annotations: claude | local | script | layer (kept in data/engine.json)."""
        if not hasattr(claude, "set"):
            return JSONResponse({"error": "Choix non disponible"}, status_code=409)
        body = await request.json()
        try:
            claude.set(str(body.get("text", "")))
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse(claude.describe())

    async def item_correction(request: Request):
        """Instruction typed by the user for one point to check (applied with « Appliquer »)."""
        rid = round_or_none(request)
        if rid is None:
            return JSONResponse({"error": "Tour inconnu"}, status_code=404)
        body = await request.json()
        try:
            loop.set_correction(rid, int(request.path_params["index"]), str(body.get("text", "")))
        except IndexError:
            return JSONResponse({"error": "Élément inconnu"}, status_code=404)
        return JSONResponse({"ok": True})

    async def item_choice(request: Request):
        """One of the ready-made choices of a point to check (-1 = none)."""
        rid = round_or_none(request)
        if rid is None:
            return JSONResponse({"error": "Tour inconnu"}, status_code=404)
        body = await request.json()
        try:
            loop.set_choice(rid, int(request.path_params["index"]), int(str(body.get("text", "")).strip()))
        except ValueError:
            return JSONResponse({"error": "Choix invalide"}, status_code=400)
        except IndexError:
            return JSONResponse({"error": "Élément ou choix inconnu"}, status_code=404)
        return JSONResponse({"ok": True})

    async def apply_corrections(request: Request):
        rid = round_or_none(request)
        if rid is None:
            return JSONResponse({"error": "Tour inconnu"}, status_code=404)
        worker.submit(lambda: loop.apply_corrections(rid))
        return JSONResponse({"ok": True})

    async def round_retry(request: Request):
        rid = int(request.path_params["rid"])
        if not db.one("SELECT 1 FROM rounds WHERE id=?", rid):
            return JSONResponse({"error": "Tour inconnu"}, status_code=404)
        worker.submit(lambda: loop.retry_round(rid))
        return JSONResponse({"ok": True})

    async def round_image(request: Request):
        rid, name = int(request.path_params["rid"]), request.path_params["name"]
        if not IMAGE_RE.match(name) or not db.one("SELECT 1 FROM rounds WHERE id=?", rid):
            return Response(status_code=404)
        f = loop.rdir(rid) / name
        return FileResponse(f) if f.exists() else Response(status_code=404)

    async def pair(request: Request):
        body = await request.json()
        try:
            remarkable.pair(settings.remarkable_dir, str(body.get("code", "")))
        except remarkable.RemarkableError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        worker.submit(loop.retry_unsent)  # versions waiting for the tablet go now
        return JSONResponse({"ok": True})

    async def unpair(request: Request):
        remarkable.unpair(settings.remarkable_dir)
        return JSONResponse({"ok": True})

    async def calibration(request: Request):
        what = request.path_params["what"]
        if what == "send":
            worker.submit(loop.calibration_send)
        elif what == "read":
            worker.submit(loop.calibration_read)
        else:
            return JSONResponse({"error": "Action inconnue"}, status_code=400)
        return JSONResponse({"ok": True})

    async def quit_(request: Request):
        if on_quit:
            on_quit()
        return JSONResponse({"ok": True})

    async def index(request: Request):
        return FileResponse(settings.web_dir / "index.html")

    routes = [
        Route("/", index),
        Route("/api/state", state),
        Route("/api/documents/{code:str}/{what:str}", action, methods=["POST"]),
        Route("/api/enroll", enroll, methods=["POST"]),
        Route("/api/rounds/{rid:int}", round_detail),
        Route("/api/engine", engine, methods=["POST"]),
        Route("/api/rounds/{rid:int}/items/{index:int}/correction", item_correction, methods=["PUT"]),
        Route("/api/rounds/{rid:int}/items/{index:int}/choice", item_choice, methods=["PUT"]),
        Route("/api/rounds/{rid:int}/corrections", apply_corrections, methods=["POST"]),
        Route("/api/rounds/{rid:int}/retry", round_retry, methods=["POST"]),
        Route("/api/rounds/{rid:int}/image/{name:str}", round_image),
        Route("/api/remarkable/pair", pair, methods=["POST"]),
        Route("/api/remarkable", unpair, methods=["DELETE"]),
        Route("/api/calibration/{what:str}", calibration, methods=["POST"]),
        Route("/api/quit", quit_, methods=["POST"]),
        Mount("/static", StaticFiles(directory=str(settings.web_dir))),
    ]
    app = Starlette(routes=routes, middleware=[Middleware(Guard, token=token, allowed_hosts=allowed_hosts)])
    app.state.ui = ui
    return app
