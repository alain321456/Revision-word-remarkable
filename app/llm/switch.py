"""The reader of the annotations, chosen in the reMarkable panel: Claude (plan or API key) or a local vision model of
Ollama. The choice is kept in data/engine.json; both stay ready, a round can be read again with the other."""
from __future__ import annotations

import json
from pathlib import Path

from .claude import LLMError

# script: the code reads the strokes, the local AI only the handwriting; layer: same code, Claude reads the notes layer
# alone (never the document) and gives its opinion on the points the code could not settle
CHOICES = ("claude", "local", "script", "layer")


class EngineSwitch:
    def __init__(self, claude, local, path: Path):
        self.clients = {"claude": claude, "local": local}
        self.path = path
        try:
            c = json.loads(path.read_text(encoding="utf-8")).get("choice")
        except (OSError, ValueError):
            c = None
        self.choice = c if c in CHOICES else ("claude" if claude is not None else "local")

    def set(self, choice: str) -> None:
        if choice not in CHOICES:
            raise ValueError("choix inconnu")
        self.choice = choice
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"choice": choice}), encoding="utf-8")

    @property
    def script_reader(self):
        """The reader of the strokes engine: the local model for « script », Claude on the notes layer for « layer »;
        None for the other choices."""
        if self.choice == "layer":
            c = self.clients.get("claude")
            if c is None:
                raise LLMError("Calque + Claude : Claude indisponible (installez Claude Code, « claude » puis /login)")
            from ..layer_read import LayerReader
            return LayerReader(c)
        if self.choice != "script":
            return None
        return self.clients.get("local") or self.clients.get("claude")

    @property
    def active(self):
        if self.choice in ("script", "layer"):  # corrections typed by the user stay read by Claude when it is there
            c = self.clients.get("claude") or self.clients.get("local")
            if c is None:
                raise LLMError("Aucun moteur disponible")
            return c
        c = self.clients.get(self.choice)
        if c is None:
            raise LLMError("Claude indisponible : installez Claude Code (« claude » puis /login) ou choisissez la lecture locale"
                           if self.choice == "claude" else "Lecture locale indisponible")
        return c

    @property
    def name(self) -> str:
        c = self.clients.get({"script": "local", "layer": "claude"}.get(self.choice, self.choice))
        return getattr(c, "name", "") if c is not None else ""

    @property
    def calls(self) -> int:
        return sum(getattr(c, "calls", 0) for c in self.clients.values() if c is not None)

    def describe(self) -> dict:
        out = {"choice": self.choice, **{k: (getattr(c, "name", "") if c is not None else "") for k, c in self.clients.items()}}
        loc = self.clients.get("local")
        out["script"] = f"Script + {getattr(loc, 'name', '')}" if loc is not None else ""
        out["layer"] = "Calque + Claude" if self.clients.get("claude") is not None else ""
        return out

    def read_page(self, *a, **kw):
        return self.active.read_page(*a, **kw)

    def read_correction(self, *a, **kw):
        return self.active.read_correction(*a, **kw)

    def read_insert_page(self, *a, **kw):
        return self.active.read_insert_page(*a, **kw)

    def _ask(self, *a, **kw):
        return self.active._ask(*a, **kw)
