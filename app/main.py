"""Entry point: uvicorn in a background thread, browser opened on the session URL, no console with pythonw.exe.
(Same launcher as agent-slides/app/main.py of the Personal-projects repository.)

    pythonw -m app               normal use (shortcut): logs in data/logs/app.log, message box on fatal error
    pythonw -m app --no-browser  at Windows start-up: the loop runs, the window opens from the shortcut
    python -m app                troubleshooting: logs in the console
    python -m app --window       pywebview window instead of the browser (if pywebview is installed)
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import secrets
import shutil
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

LOG_MAX_BYTES = 5 * 1024 * 1024
APP_NAME = "Révision Word reMarkable"


def _no_console() -> bool:
    return sys.stdout is None or sys.stderr is None


def _redirect_to_log(log_path: Path) -> None:
    """pythonw has no console: stdout/stderr (logging, uvicorn, tracebacks) go to data/logs/app.log, before uvicorn starts."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if log_path.exists() and log_path.stat().st_size > LOG_MAX_BYTES:
        log_path.replace(log_path.with_suffix(".log.1"))
    f = open(log_path, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = f


def _message_box(text: str) -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x40)
    except Exception:  # noqa: BLE001 — not Windows
        pass


_lock_file = None


def _single_instance(lock_path: Path) -> bool:
    global _lock_file
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    _lock_file = open(lock_path, "a+")
    try:
        import msvcrt
    except ImportError:  # not Windows
        import fcntl
        try:
            fcntl.flock(_lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False
    try:
        _lock_file.seek(0)
        msvcrt.locking(_lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        return True
    except OSError:
        return False


def _free_port(host: str) -> int:
    with socket.socket() as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def build(settings, claude=None, uploader=None, exporter=None):
    """Services shared by main() and the tests (same assembly as agent-taches/app/revision/service.build).

    The reader of the annotations is chosen in the window (« Lecture ») and kept in data/engine.json: Claude (Claude Code
    or API key), Local (Ollama vision model), Script + IA (the code reads the strokes, the local model the handwriting),
    Calque + Claude (same code, Claude reads the notes layer alone). data/lexique.txt (or lexique.json): the author's
    terms, suggested in the prompt then applied by the code; data/modeles.json: options per Ollama model."""
    from . import lexicon as lexmod
    from .db import Database
    from .llm import models_config
    from .llm.claude import ClaudeClient
    from .llm.claude_code import ClaudeCodeClient, find_claude
    from .loop import Loop
    from .worker import Worker
    root = settings.data_dir
    lex = lexmod.load(root)
    if lex["terms"]:
        from .llm import prompts
        prompts.LEXICON = ", ".join(lex["terms"][:300])
    mcfg = models_config.load(root)
    if claude is None:
        from .llm.ollama_vision import OllamaVisionClient
        from .llm.switch import EngineSwitch
        cloud = None
        if settings.engine == "api" and settings.anthropic_api_key:
            cloud = ClaudeClient(settings.anthropic_api_key, settings.claude_model, settings.claude_url)
        elif settings.engine == "claude-code" and (exe := find_claude(settings.claude_code_path)):
            cloud = ClaudeCodeClient(exe, settings.claude_code_model)
        local = OllamaVisionClient(settings.ollama_url, settings.ollama_model, config=mcfg)
        claude = EngineSwitch(cloud, local, root / "engine.json")
    loop = Loop(settings, Database(settings.db_path), claude, uploader=uploader, exporter=exporter)
    loop.lexicon, loop.fuzzy_min = lex, mcfg.fuzzy_min
    return loop, Worker(loop, settings.poll_seconds), claude


def main() -> None:
    ap = argparse.ArgumentParser(description="Boucle de révision Word ↔ reMarkable")
    ap.add_argument("--window", action="store_true", help="fenêtre pywebview au lieu du navigateur")
    ap.add_argument("--no-browser", action="store_true", help="démarrage de Windows : pas de fenêtre")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    from .config import load
    settings = load()
    quiet = _no_console()
    log_path = settings.data_dir / "logs" / "app.log"
    if quiet:
        _redirect_to_log(log_path)
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request to the reMarkable cloud: too much
    if not quiet:  # console mode: the journal is also written to data/logs/app.log (read back for troubleshooting)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(log_path, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logging.getLogger().addHandler(fh)
    server_file = settings.data_dir / "server.json"
    if not _single_instance(settings.data_dir / "app.lock"):
        try:  # already running: just reopen its page
            info = json.loads(server_file.read_text(encoding="utf-8"))
            if not args.no_browser:
                webbrowser.open(f"http://127.0.0.1:{info['port']}/?t={info['token']}")
        except Exception:  # noqa: BLE001
            _message_box("L'agent de révision est déjà ouvert.") if quiet else print("Déjà ouvert.")
        return
    try:
        _run(args, settings, quiet, server_file)
    except Exception:
        logging.exception("Arrêt sur erreur")
        if quiet:
            _message_box(f"L'agent de révision s'est arrêté sur une erreur.\nDétails : {log_path}")
        raise


def _run(args, settings, quiet: bool, server_file: Path) -> None:
    import uvicorn
    from .api import create_app
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    loop, worker, claude = build(settings)
    worker.start()
    stop = threading.Event()
    host = settings.host
    port = args.port or settings.port or _free_port(host)
    token = secrets.token_urlsafe(24)
    app = create_app(settings, loop, worker, token, claude, allowed_hosts={f"127.0.0.1:{port}", f"localhost:{port}"},
                     on_quit=stop.set)
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning"))
    threading.Thread(target=server.run, name="uvicorn", daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    server_file.write_text(json.dumps({"port": port, "token": token, "pid": os.getpid()}), encoding="utf-8")
    url = f"http://127.0.0.1:{port}/?t={token}"
    logging.info("Démarré sur http://127.0.0.1:%d ; Word : %s ; retours : %s ; IA %s", port, settings.docs_dir,
                 settings.inbox_dir, getattr(claude, "name", "non configurée"))
    if not quiet:
        print(f"Interface : {url}\n(Ctrl+C pour quitter)")

    def housekeeping():
        """Quitting when no tab is left (only if IDLE_QUIT_MINUTES > 0: by default the loop keeps running)."""
        while not stop.wait(5):
            idle = time.monotonic() - app.state.ui["heartbeat"]
            if settings.idle_quit_minutes and idle > settings.idle_quit_minutes * 60 and not worker.busy():
                logging.info("Aucun onglet ouvert depuis %d min : arrêt", settings.idle_quit_minutes)
                stop.set()
    threading.Thread(target=housekeeping, name="housekeeping", daemon=True).start()
    try:
        if args.no_browser:
            pass
        elif args.window:
            try:
                import webview
                webview.create_window(APP_NAME, url, width=1440, height=900, maximized=True)
                webview.start()
                stop.set()
            except ImportError:
                webbrowser.open(url)
        else:
            webbrowser.open(url)
        while not stop.wait(1):
            pass
    except KeyboardInterrupt:
        pass
    finally:
        logging.info("Arrêt")
        worker.stop()
        server.should_exit = True
        try:
            server_file.unlink(missing_ok=True)
        except OSError:
            pass
