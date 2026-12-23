"""Claude through Claude Code (`claude -p`), signed in with the user's Claude plan (Pro/Max): no API key, no credits.

Same interface as ClaudeClient (read_page, read_insert_page). For each call:
- the images (annotated page, enlarged marks) are written to a fresh temporary folder, which is the working folder of
  `claude -p` (no CLAUDE.md of any project is picked up there);
- the request goes through stdin (no command-line length limit, no quoting issue);
- only the Read tool is allowed (to look at the images); writing, shell and web tools are refused;
- the answer must be one JSON object, validated with the same pydantic models as the API client; one retry if invalid.
Usage counts against the plan's limits (5-hour session and weekly limits, shared with claude.ai).
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

from PIL import Image
from pydantic import BaseModel, ValidationError

from . import prompts
from .claude import LLMError, inline_schema
from .schemas import InsertPage, PageEdits, first_json_object, validate_lenient

log = logging.getLogger(__name__)
TIMEOUT_S = 420
IMAGE_MAX_SIDE = 1800
Runner = Callable[[list[str], str, Path], tuple[int, str, str]]


def find_claude(configured: str = "") -> str | None:
    """Path of the Claude Code command (claude.exe of the native installer, or claude.cmd of npm)."""
    if configured and Path(configured).exists():
        return configured
    for name in ("claude", "claude.exe", "claude.cmd"):
        if found := shutil.which(name):
            return found
    home = Path.home()
    for p in (home / ".local" / "bin" / "claude.exe", home / ".claude" / "local" / "claude.exe",
              home / "AppData" / "Roaming" / "npm" / "claude.cmd"):
        if p.exists():
            return str(p)
    return None


def _run(cmd: list[str], stdin: str, cwd: Path) -> tuple[int, str, str]:
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}  # always the user's plan, never a key
    r = subprocess.run(cmd, input=stdin, cwd=str(cwd), env=env, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=TIMEOUT_S, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.returncode, r.stdout, r.stderr


def _json_object(text: str) -> dict:
    """The JSON object of the answer (alone, or inside a ```json block, or surrounded by a sentence)."""
    return first_json_object(text)


class ClaudeCodeClient:
    name = "Claude Code (forfait)"

    def __init__(self, exe: str, model: str = "sonnet", runner: Runner | None = None):
        self.exe, self.model = exe, model
        self.runner = runner or _run
        self.calls = 0

    def _ask(self, system: str, request: str, images: list[tuple[str, Image.Image]], model: type[BaseModel]):
        with tempfile.TemporaryDirectory(prefix="rw-claude-") as tmp:
            folder = Path(tmp)
            listed = []
            for label, img in images:
                name = f"{len(listed) + 1:02d}.png"
                img = img.convert("RGB")
                if max(img.size) > IMAGE_MAX_SIDE:
                    k = IMAGE_MAX_SIDE / max(img.size)
                    img = img.resize((round(img.width * k), round(img.height * k)))
                img.save(folder / name)
                listed.append(f"- {folder / name} : {label}")
            schema = json.dumps(inline_schema(model), ensure_ascii=False)
            prompt = (f"{system}\n\n"
                      f"Commence par regarder ces images avec l'outil Read (chemins complets) :\n" + "\n".join(listed) +
                      f"\n\n{request}\n\n"
                      f"Réponds UNIQUEMENT par un objet JSON conforme à ce schéma, sans aucun texte autour :\n{schema}")
            cmd = [self.exe, "-p", "--output-format", "json", "--model", self.model, "--max-turns", "30",
                   "--allowedTools", "Read",
                   "--disallowedTools", "Bash", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Task"]
            last = ""
            for attempt in range(2):
                self.calls += 1
                try:
                    code, out, err = self.runner(cmd, prompt, folder)
                except FileNotFoundError as e:
                    raise LLMError("Claude Code introuvable : installez-le puis connectez-vous (commande « claude »)") from e
                except subprocess.TimeoutExpired as e:
                    raise LLMError("Claude Code n'a pas répondu à temps") from e
                try:
                    envelope = json.loads(out) if out.strip() else {}
                except json.JSONDecodeError:
                    envelope = {}
                text = envelope.get("result", "") if isinstance(envelope, dict) else ""
                if code != 0 or envelope.get("is_error"):
                    log.warning("claude -p : code %s ; sortie : %s ; erreurs : %s", code, (out or "")[:500], (err or "")[:500])
                    msg = (text or err or out).strip().splitlines()
                    detail = msg[0][:200] if msg else f"code {code}"
                    if re.search(r"limit|usage", detail, re.I):
                        raise LLMError(f"Limite d'utilisation du forfait atteinte : {detail}")
                    if re.search(r"/login|log ?in|not logged|credential|invalid api key", detail, re.I):
                        raise LLMError(f"Claude Code n'est pas connecté : lancez « claude » puis /login ({detail})")
                    raise LLMError(f"Claude Code a échoué : {detail}")
                try:
                    return validate_lenient(model, _json_object(text))
                except (ValueError, ValidationError) as e:
                    last = str(e)[:200]
                    prompt += "\n\nTa réponse précédente n'était pas un JSON valide pour ce schéma. Réponds par le JSON seul."
            raise LLMError(f"Réponse de Claude Code inexploitable : {last}")

    def read_page(self, page_img, crops, lines, marks, group, has_insert_pages) -> PageEdits:
        images = [("page annotée (cadres verts = marques détectées)", page_img)]
        images += [(prompts.crop_label(mid, color), img) for mid, color, img in crops]
        return self._ask(prompts.PAGE_SYSTEM, prompts.page_request(lines, marks, group, has_insert_pages), images,
                         PageEdits)

    def read_correction(self, images, lines, item, instruction) -> PageEdits:
        """images: [(label, image)] (the mark enlarged, the annotated page)."""
        return self._ask(prompts.CORRECTION_SYSTEM, prompts.correction_request(lines, item, instruction), images,
                         PageEdits)

    def transcribe(self, images: list[tuple[str, "Image.Image"]]) -> dict[str, tuple[str, bool, str]]:
        """Handwriting alone (script reading): {id: (text, sure, other reading)}."""
        from .schemas import Readings
        res = self._ask(prompts.TRANSCRIBE_SYSTEM, prompts.transcribe_request([i for i, _ in images]),
                        [(f"{i} : écriture seule", img) for i, img in images], Readings)
        return {r.id.strip(): (r.texte.strip(), r.sur, r.autre.strip()) for r in res.lectures}

    def read_insert_page(self, page_img) -> InsertPage:
        return self._ask(prompts.INSERT_SYSTEM, "Transcris les blocs numérotés de cette page.",
                         [("page ajoutée à la main", page_img)], InsertPage)
