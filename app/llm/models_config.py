"""Settings of the local vision models (from the vlm-local branch of Revision-word-remarkable, config/models.json).

data/modeles.json (optional; the values below when missing):
{
  "keep_alive": "10m",          kept in memory between two calls (no reload)
  "timeout_s": 900,
  "fuzzy_min": 0.85,            lexicon: a word this close to a term becomes the term
  "defaults": {"temperature": 0, "num_ctx": 16384, "seed": 0},   Ollama options of every model (seed fixed: same answer twice)
  "models": [{"name": "qwen2.5vl:7b", "label": "Qwen2.5-VL 7B", "enabled": true, "options": {"num_ctx": 8192}}, …]
}
The bench (python -m app.revision.bench) takes the enabled models when --models is not given; the options of a model are
merged over the defaults for every call to Ollama (reading in the panel and bench).
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)
FILE = "modeles.json"
DEFAULTS = {"temperature": 0.0, "num_ctx": 16384, "seed": 0}
DEFAULT_MODELS = [
    {"name": "qwen2.5vl:7b", "label": "Qwen2.5-VL 7B", "enabled": True},
    {"name": "qwen3-vl:8b", "label": "Qwen3-VL 8B", "enabled": True},
    {"name": "minicpm-v:8b", "label": "MiniCPM-V 8B", "enabled": True},
    {"name": "gemma3:12b", "label": "Gemma 3 12B (si la mémoire suffit)", "enabled": False},
]


@dataclass
class ModelsConfig:
    keep_alive: str = "10m"
    timeout_s: float = 900
    fuzzy_min: float = 0.85
    defaults: dict = field(default_factory=lambda: dict(DEFAULTS))
    models: list[dict] = field(default_factory=lambda: [dict(m) for m in DEFAULT_MODELS])

    def options(self, name: str) -> dict:
        """Ollama options of this model: defaults, then the model's own."""
        own = next((m.get("options") or {} for m in self.models if m.get("name") == name), {})
        return {**self.defaults, **own}

    def enabled(self) -> list[str]:
        return [m["name"] for m in self.models if m.get("enabled", True) and m.get("name")]


def load(root: Path | None) -> ModelsConfig:
    cfg = ModelsConfig()
    path = root / FILE if root else None
    if not path or not path.is_file():
        return cfg
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        log.warning("%s illisible, valeurs par défaut : %s", path, e)
        return cfg
    cfg.keep_alive = str(data.get("keep_alive", cfg.keep_alive))
    cfg.timeout_s = float(data.get("timeout_s", cfg.timeout_s))
    cfg.fuzzy_min = float(data.get("fuzzy_min", cfg.fuzzy_min))
    cfg.defaults = {**DEFAULTS, **(data.get("defaults") or {})}
    if isinstance(data.get("models"), list):
        cfg.models = [m for m in data["models"] if isinstance(m, dict) and m.get("name")]
    return cfg
