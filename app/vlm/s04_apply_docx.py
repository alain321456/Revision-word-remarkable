"""s04b — plan_<model>.json → output/<document>_revise_<model>.docx, through apply.apply_plan (tracked changes,
comments, « ⚠ À vérifier »). Always a copy: the reference Word file is never written by the test bench. §3 s04_apply_docx.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from docx import Document

from ..apply import Outcome, apply_plan, save_outcome
from ..docx_ops.textmodel import paragraph_texts
from .s02_infer import model_file_name

AUTHOR = "reMarkable-AI"
COMMENT_AUTHOR = "Commentaire (reMarkable)"
VERIFY_AUTHOR = "Agent révision"


def sent_paragraphs(version_dir: str, source_docx: Path) -> list[str]:
    """Paragraphs of the version sent (paras.json); without it, those of the source itself."""
    p = Path(version_dir) / "paras.json" if version_dir else None
    if p and p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return paragraph_texts(Document(str(source_docx)).element.body)


def output_path(out_dir: Path, source_docx: Path, model: str) -> Path:
    return out_dir / f"{source_docx.stem}_revise_{model_file_name(model)}.docx"


def apply(source_docx: Path, sent_paras: list[str], plan: dict, model: str, out_dir: Path) -> tuple[Path, Outcome]:
    out = output_path(out_dir, source_docx, model)
    date = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    res = apply_plan(source_docx, out, sent_paras, plan, f"{AUTHOR} ({model})", date, COMMENT_AUTHOR, VERIFY_AUTHOR)
    save_outcome(res, out.with_suffix(".json"))
    return out, res
