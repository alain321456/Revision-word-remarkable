"""s02 — every slice of the manifest → one local VLM (Ollama) → predictions/raw_<model>.json, timed. §3 s02_infer.

Same images, same prompt for every model; one file per model; never touches the manifest or the slices.
"""
from __future__ import annotations

from pathlib import Path

from .contracts import ModelSpec, ModelsConfig, RawPrediction


def model_file_name(model: str) -> str:
    """qwen2.5vl:7b → qwen2.5vl_7b (safe file name)."""
    return "".join(c if c.isalnum() or c in ".-" else "_" for c in model)


def infer(run_dir: Path, spec: ModelSpec, cfg: ModelsConfig, system_prompt: str) -> RawPrediction:
    raise NotImplementedError("V2 — client app/llm/ollama.py + boucle sur les tranches")
