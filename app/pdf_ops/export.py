"""Word → PDF. Installed Word through PowerShell/COM (same approach as agent-taches/app/convert.py, Personal-projects repository), LibreOffice as fallback.

Paths go to PowerShell through environment variables, never inside the script text. A Word instance the user already has
open is never closed. Always run on a copy of the file (the user may have the master open in Word).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TIMEOUT_S = 240

_WORD_PS = r"""
$ErrorActionPreference = 'Stop'; [Console]::OutputEncoding = [Text.Encoding]::UTF8
$w = New-Object -ComObject Word.Application
$mine = $w.Documents.Count -eq 0
$w.Visible = $false; $w.DisplayAlerts = 0
try {
  $d = $w.Documents.Open($env:RW_SRC)
  try {
    $d.TrackRevisions = $false
    # wdExportFormatPDF = 17, OpenAfterExport = false, wdExportOptimizeForPrint = 0
    $d.ExportAsFixedFormat($env:RW_DST, 17, $false, 0)
  } finally { $d.Saved = $true; $d.Close() }
} finally { if ($mine) { $w.Quit() } }
"""


class ExportError(Exception):
    pass


def _soffice() -> str | None:
    for name in ("soffice", "soffice.exe", r"C:\Program Files\LibreOffice\program\soffice.exe"):
        found = shutil.which(name) or (Path(name).exists() and name)
        if found:
            return found
    return None


def _word(src: Path, dst: Path) -> None:
    env = {**os.environ, "RW_SRC": str(src.resolve()), "RW_DST": str(dst.resolve())}
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _WORD_PS],
                           env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as e:
        raise ExportError("Export PDF trop long (Word bloqué par une fenêtre ?)") from e
    if r.returncode != 0 or not dst.exists() or dst.stat().st_size == 0:
        msg = (r.stderr or r.stdout or "").strip().splitlines()
        raise ExportError("Export PDF par Word impossible" + (f" : {msg[0][:200]}" if msg else ""))


def _libreoffice(src: Path, dst: Path) -> None:
    exe = _soffice()
    if not exe:
        raise ExportError("Ni Word ni LibreOffice trouvés pour l'export PDF")
    with tempfile.TemporaryDirectory() as tmp:
        r = subprocess.run([exe, "--headless", f"-env:UserInstallation={(Path(tmp) / 'profile').as_uri()}",
                            "--convert-to", "pdf", "--outdir", tmp, str(src)], capture_output=True, text=True,
                           timeout=TIMEOUT_S, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = Path(tmp) / f"{src.stem}.pdf"
        if r.returncode != 0 or not out.exists():
            raise ExportError("Export PDF par LibreOffice impossible")
        shutil.copy2(out, dst)


def to_pdf(docx: Path, dst: Path, engine: str = "word") -> str:
    """Export docx (a copy made here) to dst; returns the engine actually used."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "document.docx"
        shutil.copy2(docx, src)
        if engine == "word" and sys.platform == "win32":
            _word(src, dst)
            return "word"
        _libreoffice(src, dst)
        return "libreoffice"
