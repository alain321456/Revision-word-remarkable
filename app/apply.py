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
from dataclasses import dataclass, field
from pathlib import Path

from docx import Document

from .docx_ops import tracked as T
from .docx_ops.textmodel import body_paragraphs, model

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


class Applier:
    def __init__(self, doc, sent_paras: list[str], rev: T.Revisions, comment_author: str, verify_author: str):
        self.doc, self.rev = doc, rev
        self.comment_author, self.verify_author = comment_author, verify_author
        self.paras = body_paragraphs(doc.element.body)
        self.map = map_paragraphs(sent_paras, [model(p).text for p in self.paras])

    # -- locating ----------------------------------------------------------------------------------------------
    def _para(self, line: dict | None):
        if not line or line.get("para") is None:
            raise Unresolved("la marque n'est rattachée à aucune ligne du texte")
        hit = self.map.get(line["para"])
        if hit is None:
            raise Unresolved("ce paragraphe a changé dans le Word depuis l'envoi")
        idx, same = hit
        window = (line["start"], line["end"]) if same and line.get("start") is not None else None
        return self.paras[idx], window

    @staticmethod
    def _find(p, needle: str, window, what: str) -> tuple[int, int]:
        if not needle.strip():
            raise Unresolved(f"{what} manquant")
        span = T.locate(model(p).text, needle, window)
        if span is None:
            raise Unresolved(f"« {needle[:40]} » introuvable ou ambigu dans le paragraphe")
        return span

    def _point(self, p, anchor: str, side: str, window) -> int:
        a, b = self._find(p, anchor, window, "point d'insertion")
        return b if side == "apres" else a

    # -- operations ---------------------------------------------------------------------------------------------
    def run(self, e: dict, inserts: dict) -> str:
        kind = e["type"]
        if kind == "a_verifier":
            raise Unresolved(e.get("raison") or "marque à vérifier")
        if not e.get("sur", True):
            raise Unresolved(e.get("raison") or "lecture incertaine")
        p, window = self._para(e.get("line"))
        if kind == "supprimer":
            a, b = self._find(p, e["cible"], window, "texte barré")
            T.delete(p, a, b, self.rev)
            return "applied"
        if kind == "remplacer":
            a, b = self._find(p, e["cible"], window, "texte barré")
            if not e.get("texte", "").strip():
                raise Unresolved("texte de remplacement illisible")
            T.replace(p, a, b, e["texte"], self.rev)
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
            T.insert(p, pos, text, self.rev)
            return "applied"
        if kind == "deplacer":
            a, b = self._find(p, e["cible"], window, "passage à déplacer")
            moved = model(p).text[a:b]
            dest_line = e.get("dest_line") or e.get("line")
            dp, dwin = self._para(dest_line)
            self._find(dp, e.get("dest_ancre", ""), dwin, "destination")  # checked before anything is written
            T.delete(p, a, b, self.rev)
            pos = self._point(dp, e.get("dest_ancre", ""), e.get("dest_position", "apres"), None if dp is p else dwin)
            T.insert(dp, pos, moved, self.rev)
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

    def verify_note(self, e: dict, reason: str) -> bool:
        """« ⚠ À vérifier » comment at the best place still findable."""
        what = {"supprimer": "suppression", "remplacer": "remplacement", "inserer": "insertion", "deplacer": "déplacement",
                "renvoi": "renvoi", "commentaire": "commentaire"}.get(e["type"], "marque")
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
            p, window = self._para(line)
        except Unresolved:
            p = window = None
            if line and line.get("para") is not None:  # paragraph changed: nearest paragraph still there
                near = [v for k, v in sorted(self.map.items(), key=lambda kv: abs(kv[0] - line["para"]))]
                if near:
                    p = self.paras[near[0][0]]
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


def apply_plan(master: Path, out: Path, sent_paras: list[str], plan: dict, author: str, date: str,
               comment_author: str, verify_author: str) -> Outcome:
    """Write out = master + the plan (master itself is replaced by the caller, after a backup)."""
    doc = Document(str(master))
    rev = T.Revisions.for_document(doc, author, date)
    ap = Applier(doc, sent_paras, rev, comment_author, verify_author)
    res = Outcome()
    inserts = plan.get("inserts", {})
    # bottom of the document first: an operation never shifts the text of the ones still to do
    edits = sorted(plan.get("edits", []), key=lambda e: (e.get("page", 0), round(e.get("y0", 0) / 4), e.get("x0", 0)),
                   reverse=True)
    for e in edits:
        detail = {"type": e["type"], "page": e.get("page", 0) + 1, "marques": e.get("marques", []),
                  "cible": e.get("cible", ""), "texte": e.get("texte", ""), "crops": e.get("crops", [])}
        try:
            r = ap.run(e, inserts)
            if r == "comment":
                res.comments += 1
                detail["statut"] = "commentaire"
            else:
                res.applied += 1
                detail["statut"] = "appliqué"
        except Unresolved as why:
            ok = ap.verify_note(e, str(why))
            res.verify += 1
            detail["statut"] = "à vérifier" if ok else "à vérifier (non placé)"
            detail["raison"] = str(why)
        except Exception as ex:  # noqa: BLE001 — one bad operation never stops the round
            log.exception("operation failed")
            ap.verify_note(e, f"erreur du programme ({type(ex).__name__})")
            res.verify += 1
            detail["statut"] = "à vérifier"
            detail["raison"] = f"erreur du programme ({type(ex).__name__})"
        res.details.append(detail)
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
