"""s04b — plan_<model>.json → output/<document>_revise_<model>.docx, through apply.apply_plan (tracked changes,
comments, « ⚠ À vérifier »). Always a copy: the reference Word file is never written by the test bench. §3 s04_apply_docx.
"""
from __future__ import annotations

from pathlib import Path


def apply(source_docx: Path, sent_paras: list[str], plan: dict, model: str, out_dir: Path) -> Path:
    raise NotImplementedError("V3 — author « reMarkable-AI (<model>) »")
