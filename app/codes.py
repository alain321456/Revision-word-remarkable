"""Document codes: « REV-a3f2 ». They link a PDF on the tablet (file name + page footer) to a Word file and a version."""
from __future__ import annotations

import re
import secrets
import unicodedata

ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o, 1/l/i: readable in a footer, safe in a file name
NAME_RE = re.compile(r"REV-([a-z0-9]{4})\s*[-_ ]?\s*v(\d+)", re.I)
FOOTER_RE = re.compile(r"REV-([a-z0-9]{4})\s+v(\d+)\s+p(\d+)", re.I)


def new_code(taken: set[str]) -> str:
    while True:
        c = "".join(secrets.choice(ALPHABET) for _ in range(4))
        if c not in taken:
            return c


def safe_title(title: str, limit: int = 60) -> str:
    t = unicodedata.normalize("NFC", title)
    t = re.sub(r"[^\w .\-]", " ", t, flags=re.UNICODE)
    t = re.sub(r"\s+", " ", t).strip(" .-")
    return (t[:limit].rstrip(" .-")) or "Document"


def pdf_name(code: str, n: int, title: str) -> str:
    """Name of the PDF on the tablet (kept by the tablet when the document is e-mailed back)."""
    return f"REV-{code} v{n} - {safe_title(title)}.pdf"


def footer(code: str, n: int, page: int, total: int) -> str:
    return f"REV-{code} v{n} p{page}/{total}"


def parse_name(name: str) -> tuple[str, int] | None:
    m = NAME_RE.search(name or "")
    return (m.group(1).lower(), int(m.group(2))) if m else None


def parse_footer(text: str) -> tuple[str, int, int] | None:
    m = FOOTER_RE.search(text or "")
    return (m.group(1).lower(), int(m.group(2)), int(m.group(3))) if m else None
