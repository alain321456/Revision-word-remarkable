"""The author's lexicon applied by the code AFTER the reading (taken from the vlm-local branch of Revision-word-remarkable,
s03_postprocess.apply_lexicon). Before, data/lexique.txt was only suggested in the prompt.

data/lexique.txt, one entry per line (# = comment):
    UPE -> UPF        exact replacement, whole word (« → » and « => » work too); the right side is also a term
    émulsifiants      a term: a handwritten word of 4 letters or more close to it (difflib ≥ fuzzy_min) becomes it
data/lexique.json (format of vlm-local) is read too: {"exact": {"UPE": "UPF"}, "terms": ["UPF", …]}.

Every change is kept (« a → b ») on the operation and shown in « Détails ». Deterministic, no AI.
"""
from __future__ import annotations

import difflib
import json
import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)
ARROW = re.compile(r"\s*(?:->|→|=>)\s*")
TEXT_KINDS = {"inserer", "remplacer", "commentaire", "a_verifier"}  # handwriting that goes into the Word as written


def load(root: Path) -> dict:
    """{"exact": {wrong: right}, "terms": [...]} from lexique.txt and lexique.json of root (either may be missing)."""
    lex: dict = {"exact": {}, "terms": []}
    txt = root / "lexique.txt"
    if txt.is_file():
        for raw in txt.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = ARROW.split(line, maxsplit=1)
            if len(parts) == 2 and parts[0] and parts[1]:
                lex["exact"][parts[0]] = parts[1]
                lex["terms"].append(parts[1])
            else:
                lex["terms"].append(line)
    js = root / "lexique.json"
    if js.is_file():
        try:
            data = json.loads(js.read_text(encoding="utf-8"))
            lex["exact"].update({k: v for k, v in (data.get("exact") or {}).items() if not k.startswith("_")})
            lex["terms"] += [t for t in data.get("terms") or [] if isinstance(t, str)]
        except (ValueError, AttributeError) as e:
            log.warning("lexique.json illisible : %s", e)
    seen: set[str] = set()
    lex["terms"] = [t for t in lex["terms"] if t.strip() and not (t.lower() in seen or seen.add(t.lower()))]
    return lex


def terms_for_prompt(lex: dict) -> list[str]:
    return list(lex.get("terms") or [])


def apply_lexicon(text: str, lexicon: dict, fuzzy_min: float = 0.85) -> tuple[str, list[str]]:
    """Handwritten text → text with the author's terms; returns the changes « a → b »."""
    changes: list[str] = []
    for wrong, right in (lexicon.get("exact") or {}).items():
        new = re.sub(rf"(?<!\w){re.escape(wrong)}(?!\w)", right, text)
        if new != text:
            changes.append(f"{wrong} → {right}")
            text = new
    terms = [t for t in (lexicon.get("terms") or []) if " " not in t.strip()]
    if not terms:
        return text, changes
    known = {t.lower() for t in terms}

    def fix(m: re.Match) -> str:
        word = m.group()
        if len(word) < 4 or word.lower() in known:
            return word
        best = max(terms, key=lambda t: difflib.SequenceMatcher(None, word.lower(), t.lower()).ratio())
        if difflib.SequenceMatcher(None, word.lower(), best.lower()).ratio() >= fuzzy_min:
            changes.append(f"{word} → {best}")
            return best
        return word
    return re.sub(r"\w+", fix, text), changes


def apply_to_plan(plan: dict, lexicon: dict, fuzzy_min: float = 0.85) -> int:
    """Lexicon on the handwriting of every operation of plan.json (texte, 2nd reading, numbered inserts).
    The changes are kept in e["lexique"]; returns their number. The printed text (cible, ancre) is never touched."""
    if not (lexicon.get("exact") or lexicon.get("terms")):
        return 0
    n = 0
    for e in plan.get("edits", []):
        if e.get("type") not in TEXT_KINDS:
            continue
        done: list[str] = []
        for key in ("texte", "autre"):
            if (e.get(key) or "").strip():
                e[key], ch = apply_lexicon(e[key], lexicon, fuzzy_min)
                done += ch
        if done:
            e["lexique"] = list(dict.fromkeys((e.get("lexique") or []) + done))
            n += len(done)
    for ins in (plan.get("inserts") or {}).values():
        if isinstance(ins, dict) and (ins.get("texte") or "").strip():
            ins["texte"], ch = apply_lexicon(ins["texte"], lexicon, fuzzy_min)
            if ch:
                ins["lexique"] = list(dict.fromkeys((ins.get("lexique") or []) + ch))
                n += len(ch)
    return n
