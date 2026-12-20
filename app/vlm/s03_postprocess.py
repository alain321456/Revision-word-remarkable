"""s03 — raw_<model>.json → clean_<model>.json + plan_<model>.json (pure Python). §3 s03_postprocess.

1. lexicon on handwritten text; 2. anchors found in the paragraph (tracked.locate, then difflib ≥ fuzzy_min) — the
document's text is kept, never the model's; 3. overlapping ops in a paragraph → both warnings; low confidence,
flag_arrow, uncertain → warnings. Nothing is dropped silently.
"""
from __future__ import annotations

from pathlib import Path

from .contracts import CleanPrediction, Manifest, ModelsConfig, RawPrediction


def postprocess(manifest: Manifest, raw: RawPrediction, lexicon: dict, cfg: ModelsConfig) -> CleanPrediction:
    raise NotImplementedError("V3")


def to_plan(manifest: Manifest, clean: CleanPrediction) -> dict:
    """plan.json understood by apply.apply_plan (contracts.PLAN_TYPE; warnings → a_verifier with the slice image)."""
    raise NotImplementedError("V3")


def write(run_dir: Path, clean: CleanPrediction, plan: dict) -> None:
    raise NotImplementedError("V3")
