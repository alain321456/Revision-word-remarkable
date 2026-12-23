"""Plan → master .docx: tracked changes (author « Révision reMarkable »), blue comments, « ⚠ À vérifier » comments.

The plan refers to the text of the version sent (paragraph index + character span of the line). The master may have changed
since (the user accepted changes or edited in Word): its paragraphs are aligned with the sent ones first; an operation on a
paragraph that no longer matches becomes « À vérifier » instead of being applied blindly. Every operation is located by
its exact text (cible / ancre), first inside the line where the mark is, then in the whole paragraph; no unique match =
« À vérifier ». Nothing is ever guessed.
"""
from __future__ import annotations

import difflib
import json
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from docx import Document

from .docx_ops import tracked as T
from .docx_ops.textmodel import body_paragraphs, model, q

log = logging.getLogger(__name__)


class Unresolved(Exception):
    """French reason: the operation becomes « À vérifier »."""


@dataclass
class Outcome:
    applied: int = 0
    comments: int = 0
    verify: int = 0
    details: list[dict] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.applied or self.comments or self.verify)


def map_paragraphs(sent: list[str], current: list[str]) -> dict[int, tuple[int, bool]]:
    """sent index → (current index, identical text)."""
    out: dict[int, tuple[int, bool]] = {}
    sm = difflib.SequenceMatcher(None, sent, current, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                out[i1 + k] = (j1 + k, True)
        elif tag == "replace" and i2 - i1 == j2 - j1:
            for k in range(i2 - i1):
                if difflib.SequenceMatcher(None, sent[i1 + k], current[j1 + k]).ratio() > 0.85:
                    out[i1 + k] = (j1 + k, False)
    return out


def _units(s: str) -> list[str]:
    """Words, and the signs that carry a meaning: %, <, parenthesis, and the dash of a range or of a negative number."""
    s = T.normalize(s)[0]
    return [m[0] for m in T.TOKEN_RE.finditer(s) if not m[0].isspace()
            and (m[0] not in T.SOFT_SIGNS or (m[0] == "-" and s[m.end():].lstrip()[:1].isdigit()))]


def check_reordering(target: str, final: str, struck: list[str], added: list[str]) -> None:
    """A new order may lose no word and invent none: final = target − struck + added, word by word."""
    have, gone, new = Counter(_units(target)), Counter(_units(" ".join(struck))), Counter(_units(" ".join(added)))
    if gone - have:
        raise Unresolved(f"texte dit barré mais absent du passage : {', '.join(sorted(gone - have))}")
    expected, got = have - gone + new, Counter(_units(final))
    if lost := expected - got:
        raise Unresolved(f"nouvel ordre : mot(s) perdu(s) sans être barré(s) : {', '.join(sorted(lost))}")
    if extra := got - expected:
        raise Unresolved(f"nouvel ordre : mot(s) ajouté(s) sans être écrit(s) : {', '.join(sorted(extra))}")


class Applier:
    def __init__(self, doc, sent_paras: list[str], rev: T.Revisions, comment_author: str, verify_author: str):
        self.doc, self.rev = doc, rev
        self.comment_author, self.verify_author = comment_author, verify_author
        self.paras = body_paragraphs(doc.element.body)
        self.breaks: list = []  # places of the new paragraphs, split once every other operation is done
        self.struck: dict[int, list[tuple[str, str]]] = {}  # paragraph → (struck text, its replacement) of this round
        self.ctx, self.occ = "", None  # context and occurrence (k of n) of the operation being applied
        # a paragraph cut by a « // » of ours since the sending counts as the one that was sent; one already cut when it
        # was sent is found as it is
        found = {j for j, _ in map_paragraphs(sent_paras, [model(p).text for p in self.paras]).values()}
        self.groups: list[list] = []
        joined = False
        for i, p in enumerate(self.paras):
            if joined and i not in found and i - 1 not in found:
                self.groups[-1].append(p)
            else:
                self.groups.append([p])
            mark = p.find(f"{q('pPr')}/{q('rPr')}/{q('ins')}")
            joined = mark is not None and mark.get(q("author")) == rev.author
        self.map = map_paragraphs(sent_paras, ["".join(model(p).text for p in g) for g in self.groups])

    # -- locating ----------------------------------------------------------------------------------------------
    def _para(self, line: dict | None, needle: str = ""):
        """Paragraph of the line and the place of the line in it; needle chooses the part of a paragraph cut in two."""
        if not line or line.get("para") is None:
            raise Unresolved("la marque n'est rattachée à aucune ligne du texte")
        hit = self.map.get(line["para"])
        if hit is None:
            raise Unresolved("ce paragraphe a changé dans le Word depuis l'envoi")
        idx, same = hit
        window = (line["start"], line["end"]) if same and line.get("start") is not None else None
        group = self.groups[idx]
        if len(group) == 1:
            return group[0], window
        parts, start = [], 0
        for p in group:
            size = len(model(p).text)
            w = (max(window[0] - start, 0), min(window[1] - start, size)) if window else None
            parts.append((p, w if w and w[1] > w[0] else None))
            start += size
        if needle.strip():  # searched in the whole paragraph, as if it were not cut
            span = T.locate("".join(model(p).text for p in group), needle, window)
            start = 0
            for p in group:
                end = start + len(model(p).text)
                if span and start <= span[0] and span[1] <= end:
                    return p, (span[0] - start, span[1] - start)
                start = end
            raise Unresolved(f"« {needle[:40]} » introuvable ou ambigu dans le paragraphe")
        return next((x for x in parts if x[1]), parts[0])

    ctx: str = ""  # words around the target chosen by the user among several places (« contexte » of a choice)

    def _find(self, p, needle: str, window, what: str) -> tuple[int, int]:
        if not needle.strip():
            raise Unresolved(f"{what} manquant")
        text = model(p).text
        span = T.locate(text, needle, window)
        if span is None and self.occ and self.occ[1] == len(whole_hits(text, needle)):
            # short paragraph, word repeated: the contexts all look alike; the choice says which one (k of n)
            span = whole_hits(text, needle)[self.occ[0]]
        if span is None and self.ctx:
            hits = whole_hits(text, needle)
            scored = sorted(((difflib.SequenceMatcher(None, text[max(0, a - 30):b + 30], self.ctx).ratio(), (a, b))
                             for a, b in hits), reverse=True)
            if scored and (len(scored) == 1 or scored[0][0] > scored[1][0] + 0.05):
                span = scored[0][1]
        if span is None:
            raise Unresolved(f"« {needle[:40]} » introuvable ou ambigu dans le paragraphe")
        return span

    def _point(self, p, anchor: str, side: str, window) -> int:
        try:
            a, b = self._find(p, anchor, window, "point d'insertion")
        except Unresolved:
            # the anchor was read before a word of it was struck in this round (« chat noir dort », « noir » struck):
            # found again without that word, or with what replaced it
            for old, new in reversed(self.struck.get(id(p), [])):
                pat = re.compile(r"(?<!\w)" + re.escape(old.strip()) + r"(?!\w)")
                if not old.strip() or not pat.search(anchor):
                    continue
                shorter = " ".join(pat.sub(new.strip(), anchor).split())
                if shorter and shorter != anchor:
                    try:
                        a, b = self._find(p, shorter, window, "point d'insertion")
                        break
                    except Unresolved:
                        continue
            else:
                raise
        return b if side == "apres" else a

    def _typo(self, p, text: str) -> str:
        """New text in the typography of the document: non-breaking space before « : ; ! ? » and curly apostrophe
        when the paragraph (else the document) writes them so."""
        if not hasattr(self, "_sample"):
            self._sample = " ".join(model(x).text for x in self.paras[:200])
        for sample in (model(p).text, self._sample):
            nb = re.search(r"([\u00a0\u202f])[:;!?»]", sample) or re.search(r"«([\u00a0\u202f])", sample)
            plain = re.search(r"\w [:;!?]", sample)
            if nb or plain or "\u2019" in sample or "'" in sample:
                break
        else:
            return text
        if nb and not plain:
            sp = nb.group(1)
            text = re.sub(r"[ \u00a0\u202f]?([:;!?»])", lambda m: (sp if m.start() > 0 else "") + m.group(1), text)
            text = re.sub(r"«[ \u00a0\u202f]?", "«" + sp, text)
        if "\u2019" in sample and "'" not in sample:
            text = text.replace("'", "\u2019")
        return text

    def _strike(self, p, old: str, new: str = "") -> None:
        self.struck.setdefault(id(p), []).append((old, new))

    # -- operations ---------------------------------------------------------------------------------------------
    def run(self, e: dict, inserts: dict) -> str:
        kind = e["type"]
        self.ctx = e.get("contexte") or ""
        occ = e.get("occurrence")
        self.occ = (int(occ[0]), int(occ[1])) if isinstance(occ, (list, tuple)) and len(occ) == 2 else None
        if kind == "a_verifier":
            raise Unresolved(e.get("raison") or "marque à vérifier")
        if not e.get("sur", True):
            raise Unresolved(e.get("raison") or "lecture incertaine")
        p, window = self._para(e.get("line"), e.get("cible") or e.get("ancre", ""))
        if kind == "supprimer":
            a, b = self._find(p, e["cible"], window, "texte barré")
            T.delete(p, a, b, self.rev)
            self._strike(p, e["cible"])
            return "applied"
        if kind == "remplacer":
            a, b = self._find(p, e["cible"], window, "texte barré")
            if not e.get("texte", "").strip():
                raise Unresolved("texte de remplacement illisible")
            if e["texte"].strip()[0] in ".," and a > 0 and model(p).text[a - 1] == " ":
                a -= 1  # « et à » → « . A »: the full stop goes right after the word before
            T.replace(p, a, b, self._typo(p, e["texte"]), self.rev)
            self._strike(p, e["cible"], e["texte"])
            return "applied"
        if kind == "reformuler":
            a, b = self._find(p, e["cible"], window, "passage à réordonner")
            final = " ".join(e.get("texte", "").split())
            if not final:
                raise Unresolved("passage final manquant")
            old = model(p).text[a:b]
            struck, added = e.get("barres") or [], e.get("ajouts") or []
            final = T.keep_original_signs(old, final, " ".join(struck), " ".join(added))
            check_reordering(old, final, struck, added)
            if not T.rewrite(p, a, b, final, self.rev):
                raise Unresolved("nouvel ordre identique au texte actuel")
            return "applied"
        if kind == "saut":
            pos = self._point(p, e.get("ancre", ""), e.get("position", "avant"), window)
            text = model(p).text
            while pos < len(text) and text[pos].isspace():
                pos += 1
            if not text[:pos].strip() or not text[pos:].strip():
                raise Unresolved("ce texte est déjà au début d'un paragraphe")
            run = T.run_at(p, pos)
            if all(run is not r for r, _ in self.breaks):  # the two strokes of « // » read twice: one new paragraph
                self.breaks.append((run, e))
            return "applied"
        if kind in ("inserer", "renvoi"):
            text = e.get("texte", "")
            if kind == "renvoi":
                ins = inserts.get(str(e.get("numero")))
                if not ins:
                    raise Unresolved(f"texte du renvoi {e.get('numero')} introuvable sur les pages ajoutées")
                if not ins.get("sur", True) or "[?]" in ins["texte"]:
                    raise Unresolved(f"renvoi {e.get('numero')} : écriture incertaine")
                text = ins["texte"]
            if not text.strip():
                raise Unresolved("texte à insérer illisible")
            pos = self._point(p, e.get("ancre", ""), e.get("position", "apres"), window)
            T.insert(p, pos, self._typo(p, text), self.rev)
            return "applied"
        if kind == "deplacer":
            a, b = self._find(p, e["cible"], window, "passage à déplacer")
            moved = T.pieces_of(p, a, b)  # with their format, taken before the deletion
            dest_line = e.get("dest_line") or e.get("line")
            dp, dwin = self._para(dest_line, e.get("dest_ancre", ""))
            self._find(dp, e.get("dest_ancre", ""), dwin, "destination")  # checked before anything is written
            T.delete(p, a, b, self.rev)
            pos = self._point(dp, e.get("dest_ancre", ""), e.get("dest_position", "apres"), None if dp is p else dwin)
            T.insert_pieces(dp, pos, moved, self.rev)
            return "applied"
        if kind == "commentaire":
            if not e.get("texte", "").strip():
                raise Unresolved("commentaire illisible")
            if e.get("cible", "").strip():
                a, b = self._find(p, e["cible"], window, "passage commenté")
            else:
                a, b = window or (0, len(model(p).text))
            if not T.comment(self.doc, p, a, b, e["texte"].strip(), self.comment_author):
                raise Unresolved("aucun texte où accrocher le commentaire")
            return "comment"
        raise Unresolved(f"opération inconnue : {kind}")

    def split_paragraphs(self) -> list[dict]:
        """New paragraphs (« // »), last of all: the other operations refer to the paragraphs as they were sent.
        Returns the operations that found no place any more."""
        return [e for run, e in reversed(self.breaks) if not T.split_paragraph(run, self.rev)]

    def options(self, e: dict, why: str, inserts: dict) -> list[dict]:
        text = None
        try:
            line = e.get("line")
            if line and line.get("para") is not None:
                hit = self.map.get(line["para"])
                if hit is not None and hit[1] and len(self.groups[hit[0]]) == 1:  # paragraph as sent, not cut
                    text = model(self.groups[hit[0]][0]).text
        except Exception:  # noqa: BLE001 — the choices are a help, never a reason to fail
            text = None
        try:
            return options_for(e, why, inserts, text)
        except Exception:  # noqa: BLE001
            log.exception("choices of a point to check")
            return [{"label": "Ignorer la marque", "edits": []}]

    def verify_note(self, e: dict, reason: str) -> bool:
        """« ⚠ À vérifier » comment at the best place still findable."""
        what = {"supprimer": "suppression", "remplacer": "remplacement", "inserer": "insertion", "deplacer": "déplacement",
                "renvoi": "renvoi", "reformuler": "nouvel ordre", "saut": "nouveau paragraphe", "commentaire": "commentaire"}.get(e["type"], "marque")
        bits = [f"⚠ À vérifier — {what}, page {e.get('page', 0) + 1}"]
        if e.get("marques"):
            bits[0] += f" ({', '.join(e['marques'])})"
        bits.append(reason)
        if e.get("texte"):
            bits.append(f"lu : « {e['texte'][:300]} »")
        if e.get("crops"):
            bits.append(f"image : {e['crops'][0]}")
        text = " · ".join(bits)
        line = e.get("line")
        try:
            p, window = self._para(line, e.get("cible") or e.get("ancre", ""))
        except Unresolved:
            p = window = None
            if line and line.get("para") is not None:  # paragraph changed: nearest paragraph still there
                near = [v for k, v in sorted(self.map.items(), key=lambda kv: abs(kv[0] - line["para"]))]
                if near:
                    p = self.groups[near[0][0]][0]
        if p is None:
            p = next((x for x in self.paras if model(x).text.strip()), None)
            if p is None:
                return False
        a, b = window or (0, len(model(p).text))
        try:
            if e.get("cible"):
                a, b = T.locate(model(p).text, e["cible"], window) or (a, b)
        except Exception:  # noqa: BLE001
            pass
        return T.comment(self.doc, p, a, b, text, self.verify_author, "AV")


# ------------------------------------------------------------------------------------------------- choices
TWO_READINGS = re.compile(r"«\s*(.+?)\s*»\s*ou\s*«\s*(.+?)\s*»")


def _cut(s: str, n: int = 60) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[:n - 1] + "…"


def whole_hits(text: str, needle: str) -> list[tuple[int, int]]:
    """Occurrences of needle that are not inside a longer word (« la » is not in « dépolarisation »)."""
    hits = T.find_all(text, needle)
    n = needle.strip()

    def ok(a: int, b: int) -> bool:
        return not ((n[:1].isalnum() and a > 0 and text[a - 1].isalnum())
                    or (n[-1:].isalnum() and b < len(text) and text[b].isalnum()))
    return [h for h in hits if ok(*h)] or hits


def describe(e: dict) -> str:
    """One line in French for a button: what this operation does to the Word file."""
    t, c, x, a = e["type"], _cut(e.get("cible", "")), _cut(e.get("texte", "")), _cut(e.get("ancre", ""), 40)
    side = "avant" if e.get("position") == "avant" else "après"
    return {"supprimer": f"Supprimer « {c} »",
            "remplacer": f"Remplacer « {c} » par « {x} »",
            "reformuler": f"Réécrire « {c} » en « {x} »",
            "inserer": f"Insérer « {x} » {side} « {a} »",
            "saut": f"Nouveau paragraphe avant « {a} »",
            "deplacer": f"Déplacer « {c} » {'avant' if e.get('dest_position') == 'avant' else 'après'} "
                        f"« {_cut(e.get('dest_ancre', ''), 40)} »",
            "commentaire": f"Commentaire « {x} »" + (f" sur « {c} »" if c else ""),
            }.get(t, t)


def options_for(e: dict, why: str, inserts: dict | None = None, para_text: str | None = None) -> list[dict]:
    """Ready-made ways to settle a point « À vérifier », each [{label, edits}]; the last one ignores the mark.
    - the reader's alternatives (« choix »: other place, other reading) and its second reading of the text (« autre »);
    - « deux lectures … « A » ou « B » » (two calls disagreed): both;
    - a target found several times in its paragraph: one choice per place (the line window narrowed to it);
    - an uncertain reading: as it was read;
    - a handwritten note with no operation: inserted at the end of its line, or a Word comment."""
    opts: list[dict] = []
    seen: set[str] = set()

    def add(edit: dict, label: str | None = None) -> None:
        d = {k: v for k, v in edit.items() if k not in ("choix", "autre")}
        d["sur"] = True
        if d["type"] == "renvoi":  # the added page's text comes in: an ordinary insertion
            ins = (inserts or {}).get(str(d.get("numero")))
            if not ins or not ins.get("texte", "").strip():
                return
            d = {**d, "type": "inserer", "texte": ins["texte"].replace("[?]", "").strip()}
        if d["type"] in ("remplacer", "inserer", "commentaire", "reformuler") and not d.get("texte", "").strip():
            return
        line = d.get("line") or {}
        key = json.dumps([d["type"], d.get("cible"), d.get("texte"), d.get("ancre"), d.get("position"),
                          d.get("dest_ancre"), line.get("start"), line.get("end"), d.get("contexte"), d.get("occurrence")], ensure_ascii=False)
        if key not in seen:
            seen.add(key)
            opts.append({"label": label or describe(d), "edits": [d]})

    kind = e["type"]
    for alt in e.get("choix") or []:
        add({**e, **alt.get("edit", alt)}, alt.get("label"))
    if kind != "a_verifier":
        m = TWO_READINGS.search(why or "") or TWO_READINGS.search(e.get("raison") or "")
        if m and "destination" in (why + (e.get("raison") or "")):
            add({**e, "dest_ancre": m.group(1)})
            add({**e, "dest_ancre": m.group(2)})
        elif m and kind in ("remplacer", "supprimer", "reformuler") and "texte" not in (why + (e.get("raison") or "")):
            add({**e, "cible": m.group(1)})
            add({**e, "cible": m.group(2)})
        elif m and kind in ("inserer", "commentaire", "remplacer"):  # « deux lectures du texte »
            add({**e, "texte": m.group(1)})
            add({**e, "texte": m.group(2)})
        needle = e.get("cible") or e.get("ancre") or ""
        line = e.get("line")
        if "ambigu" in (why or "") and para_text and needle and line and line.get("start") is not None:
            hits = whole_hits(para_text, needle)
            if 1 <= len(hits) <= 5:  # one whole word only: the others were inside longer words
                for k, (a, b) in enumerate(hits, 1):
                    ctx = _cut(para_text[max(0, a - 25):b + 25], 70)
                    add({**e, "contexte": para_text[max(0, a - 30):b + 30], "occurrence": [k - 1, len(hits)]},
                        f"{describe(e)} — {k}ᵉ : « {ctx} »" if len(hits) > 1 else f"{describe(e)} : « {ctx} »")
        if not any(o for o in opts):
            add(e)
        if e.get("autre", "").strip():
            add({**e, "texte": e["autre"].strip()})
    else:
        text = (e.get("texte") or "").strip()
        line = e.get("line") or {}
        words = (line.get("text") or "").split()
        if text and words:
            add({**e, "type": "inserer", "ancre": " ".join(words[-3:]), "position": "apres", "texte": text},
                f"Insérer « {_cut(text)} » à la fin de la ligne")
            add({**e, "type": "commentaire", "texte": text}, f"En faire un commentaire Word : « {_cut(text)} »")
    opts.append({"label": "Ignorer la marque", "edits": []})
    return opts


CONFLICT = "conflit avec une autre correction du même passage"
SPAN_KINDS = {"supprimer", "remplacer", "reformuler", "deplacer"}
POINT_KINDS = {"inserer", "renvoi"}


def mark_conflicts(ap: "Applier", edits: list[dict]) -> int:
    """Two corrections of one paragraph that change overlapping text, an insertion inside a struck passage, or two
    different insertions at the same point: both become « À vérifier » (from vlm-local, s03_postprocess._conflicts),
    instead of a result that depends on the order they are applied in. Found where they are in the Word, before any
    change. Returns how many were marked."""
    placed: list[tuple[int, str, tuple[int, int], dict]] = []
    for e in edits:
        kind = e.get("type")
        if kind not in SPAN_KINDS | POINT_KINDS or not e.get("sur", True):
            continue
        ap.ctx = e.get("contexte") or ""
        occ = e.get("occurrence")
        ap.occ = (int(occ[0]), int(occ[1])) if isinstance(occ, (list, tuple)) and len(occ) == 2 else None
        try:
            p, window = ap._para(e.get("line"), e.get("cible") or e.get("ancre", ""))
            if kind in SPAN_KINDS:
                span = ap._find(p, e.get("cible", ""), window, "texte")
            else:
                x = ap._point(p, e.get("ancre", ""), e.get("position", "apres"), window)
                span = (x, x)
        except Unresolved:
            continue  # it will say why itself
        placed.append((id(p), kind, span, e))
    ap.ctx, ap.occ = "", None
    hit: set[int] = set()
    for i, (pa, ka, sa, ea) in enumerate(placed):
        for pb, kb, sb, eb in placed[i + 1:]:
            if pa != pb:
                continue
            a_pt, b_pt = ka in POINT_KINDS, kb in POINT_KINDS
            if not a_pt and not b_pt:
                clash = sa[0] < sb[1] and sb[0] < sa[1]
            elif a_pt and b_pt:  # same point: a conflict unless it is the same text read twice
                clash = sa[0] == sb[0] and " ".join((ea.get("texte") or "").split()) != " ".join((eb.get("texte") or "").split())
            else:
                (s, _), (x, _) = (sa, sb) if b_pt else (sb, sa)
                end = (sa if b_pt else sb)[1]
                clash = s < x < end
            if clash:
                hit.update((id(ea), id(eb)))
    n = 0
    for _, _, _, e in placed:
        if id(e) in hit:
            e["sur"] = False
            e["raison"] = CONFLICT + (f" ; {e['raison']}" if e.get("raison") and CONFLICT not in e["raison"] else "")
            n += 1
    return n


def apply_plan(master: Path, out: Path, sent_paras: list[str], plan: dict, author: str, date: str,
               comment_author: str, verify_author: str, notes: bool = True) -> Outcome:
    """Write out = master + the plan (master itself is replaced by the caller, after a backup).
    notes=False: an operation that cannot be placed adds no « À vérifier » comment (corrections asked by the user)."""
    doc = Document(str(master))
    rev = T.Revisions.for_document(doc, author, date)
    ap = Applier(doc, sent_paras, rev, comment_author, verify_author)
    res = Outcome()
    inserts = plan.get("inserts", {})
    # bottom of the document first: an operation never shifts the text of the ones still to do
    edits = sorted(plan.get("edits", []), key=lambda e: (e.get("page", 0), round(e.get("y0", 0) / 4), e.get("x0", 0)),
                   reverse=True)
    if notes:  # a round read on the tablet (not the corrections asked by the user, applied one by one)
        mark_conflicts(ap, edits)
    for e in edits:
        detail = {"type": e["type"], "page": e.get("page", 0) + 1, "marques": e.get("marques", []),
                  "cible": e.get("cible", ""), "texte": e.get("texte", ""), "crops": e.get("crops", []),
                  "line": e.get("line")}
        if e.get("lexique"):  # handwriting changed by the author's lexicon (« UPE → UPF »)
            detail["lexique"] = e["lexique"]
        if e.get("avis"):  # point settled by Claude's opinion: keep the trace (what was read before, why)
            detail["avis"] = e.get("raison", "avis de Claude")
            if e.get("avant"):
                detail["avant"] = e["avant"]
        try:
            r = ap.run(e, inserts)
            if r == "comment":
                res.comments += 1
                detail["statut"] = "commentaire"
            else:
                res.applied += 1
                detail["statut"] = "appliqué"
        except Unresolved as why:
            ok = ap.verify_note(e, str(why)) if notes else False
            res.verify += 1
            detail["statut"] = "à vérifier" if ok else "à vérifier (non placé)"
            detail["raison"] = str(why)
            detail["options"] = ap.options(e, str(why), inserts)
        except Exception as ex:  # noqa: BLE001 — one bad operation never stops the round
            log.exception("operation failed")
            if notes:
                ap.verify_note(e, f"erreur du programme ({type(ex).__name__})")
            res.verify += 1
            detail["statut"] = "à vérifier"
            detail["raison"] = f"erreur du programme ({type(ex).__name__})"
        res.details.append(detail)
    done = list(zip(edits, res.details))
    for e in ap.split_paragraphs():
        why = "le texte qui devait commencer le nouveau paragraphe a été supprimé"
        ok = ap.verify_note(e, why) if notes else False
        res.applied -= 1
        res.verify += 1
        next(d for x, d in done if x is e).update(statut="à vérifier" if ok else "à vérifier (non placé)", raison=why)
    res.details.reverse()
    used = {str(e.get("numero")) for e in edits if e["type"] == "renvoi"}
    for num, ins in inserts.items():  # an insertion written on an added page but never called from the text
        if num not in used:
            e = {"type": "renvoi", "page": 0, "texte": ins["texte"], "crops": [ins.get("image", "")], "line": None}
            ap.verify_note(e, f"renvoi {num} écrit sur une page ajoutée mais introuvable dans le texte")
            res.verify += 1
            res.details.append({"type": "renvoi", "page": 0, "marques": [], "cible": "", "texte": ins["texte"],
                                "crops": e["crops"], "statut": "à vérifier", "raison": "renvoi sans numéro dans le texte"})
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    return res


def save_outcome(res: Outcome, path: Path) -> None:
    path.write_text(json.dumps({"applied": res.applied, "comments": res.comments, "verify": res.verify,
                                "details": res.details}, ensure_ascii=False, indent=1), encoding="utf-8")


def remove_verify_comment(path: Path, crop: str, page: int, marks: list[str], verify_author: str) -> bool:
    """Remove the « ⚠ À vérifier » comment of one mark (found by the image name of the mark, else page + marks)."""
    from .docx_ops.textmodel import q
    doc = Document(str(path))
    try:
        comments = list(doc.comments)
    except Exception:  # noqa: BLE001 — no comments part
        return False
    want_marks = ", ".join(marks or [])
    best, best_score = None, 0
    for c in comments:
        if c.author != verify_author or not c.text.startswith("⚠"):
            continue
        parts = [x.strip() for x in c.text.split(" · ")]
        head = re.search(r"\bpage (\d+)(?: \(([^)]*)\))?$", parts[0])
        same_page = bool(head) and int(head.group(1)) == int(page or 0)
        same_marks = bool(head) and (head.group(2) or "") == want_marks
        has_crop = bool(crop) and f"image : {crop}" in parts
        if crop and not has_crop:
            continue
        if not crop and not (same_page and same_marks):
            continue
        score = 1 + 2 * has_crop + same_page + 2 * same_marks  # several marks can share one crop: the exact one wins
        if score > best_score:
            best, best_score = str(c.comment_id), score
    target = best
    if target is None:
        return False
    body = doc.element.body
    for tag in ("commentRangeStart", "commentRangeEnd"):
        for el in list(body.iter(q(tag))):
            if el.get(q("id")) == target:
                el.getparent().remove(el)
    for ref in list(body.iter(q("commentReference"))):
        if ref.get(q("id")) == target:
            r = ref.getparent()
            r.getparent().remove(r)
    elm = doc.comments._comments_elm
    for c in list(elm.findall(q("comment"))):
        if c.get(q("id")) == target:
            elm.remove(c)
    doc.save(str(path))
    return True
