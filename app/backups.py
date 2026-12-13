"""Timestamped copies of the user's .docx before every write (data/backups/<file stem>/)."""
from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path


def backup(file: Path, backups_dir: Path, keep: int = 20) -> Path:
    d = backups_dir / file.stem
    d.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S_%f")
    dst = d / f"{file.stem}_{stamp}{file.suffix}"
    shutil.copy2(file, dst)
    for old in list_backups(file, backups_dir)[keep:]:
        old.unlink(missing_ok=True)
    return dst


def list_backups(file: Path, backups_dir: Path) -> list[Path]:
    """Newest first."""
    d = backups_dir / file.stem
    return sorted(d.glob(f"{file.stem}_*{file.suffix}"), reverse=True) if d.exists() else []
