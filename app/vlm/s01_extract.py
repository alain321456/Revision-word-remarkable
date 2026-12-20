"""s01 — annotated PDF → one image per annotated paragraph + manifest.json (pure Python, no AI). docs/pipeline_vlm.md §3.

Reuse: interpret.match_pages (pages), ink.detect / tablet_fetch strokes (ink), interpret._touched (mark → lines),
pagemap.load (lines ↔ paragraphs), pagemap.render (200 dpi), ink.GUIDE (frame color, never a pen color).
"""
from __future__ import annotations

from pathlib import Path

from .contracts import Manifest


def extract(version_dir: Path, returned_pdf: Path, docx_name: str, run_dir: Path, dpi: int = 200,
            margin_pt: float = 28) -> Manifest:
    """Write run_dir/manifest.json and run_dir/slices/*.png; paragraphs without ink are left out."""
    raise NotImplementedError("V1 — voir docs/pipeline_vlm.md §3 s01_extract")
