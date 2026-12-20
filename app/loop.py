"""The revision loop.

    Word in DOCS_DIR ──enroll──▶ code REV-xxxx, v1 ──send_version──▶ display copy → PDF → code on every page → page map
         ▲                                                              │ → reMarkable folder « Révision »
         │                                                              ▼
    apply_round ◀── plan.json ◀── analyze_round ◀── process_return ◀── PDF annotated, e-mailed, dropped by Power Automate
    (tracked changes + comments in the Word, after a backup)              in INBOX_DIR (name « REV-xxxx vN - … .pdf »)
         │
         └──▶ send_version (vN+1, this round's changes shaded) … until a version comes back without any mark.

Everything here is deterministic except analyze_round (Claude reads the marks). One worker thread calls tick().
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from docx import Document

from . import apply, backups, interpret
from .codes import new_code, parse_footer, parse_name, pdf_name
from .db import Database, now
from .docx_ops.display import make_display_copy
from .docx_ops.textmodel import paragraph_texts
from .llm.claude import LLMError
from .pdf_ops import export, pagemap, stamp

log = logging.getLogger(__name__)
Uploader = Callable[[Path, str], str]
Exporter = Callable[[Path, Path], str]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def file_busy(path: Path) -> bool:
    """True while Word has the file open (owner file « ~$… » or write lock)."""
    if path.with_name("~$" + path.name[2:]).exists() or path.with_name("~$" + path.name).exists():
        return True
    try:
        with open(path, "r+b"):
            return False
    except OSError:
        return True


def stamp_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Loop:
    def __init__(self, settings, db: Database, claude=None, uploader: Uploader | None = None,
                 exporter: Exporter | None = None):
        self.s, self.db, self.claude = settings, db, claude
        self.uploader = uploader or self._remarkable_upload
        self.exporter = exporter or (lambda src, dst: export.to_pdf(src, dst, settings.pdf_engine))
        self._seen: dict[str, tuple[int, float, int]] = {}
        self._last_send_retry = 0.0
        self.inbox_error = ""
        self._foreign: set[str] = set()
        for d in (settings.docs_dir, settings.data_dir):
            d.mkdir(parents=True, exist_ok=True)
        cols = {r["name"] for r in db.query("PRAGMA table_info(versions)")}
        if "rm_id" not in cols:  # id of the document in the reMarkable cloud (« Récupérer de la tablette »)
            with db.tx() as c:
                c.execute("ALTER TABLE versions ADD COLUMN rm_id TEXT")
        self._inbox_ready()

    def _inbox_ready(self) -> bool:
        """The return folder (OneDrive) may be missing or mistyped in .env: never a crash, a message in the window."""
        try:
            self.s.inbox_dir.mkdir(parents=True, exist_ok=True)
            self.inbox_error = ""
            return True
        except OSError as e:
            msg = f"Dossier des retours inaccessible : {self.s.inbox_dir} — corrigez INBOX_DIR dans .env puis relancez l'agent"
            if msg != self.inbox_error:
                log.warning("%s (%s)", msg, e)
            self.inbox_error = msg
            return False

    # ------------------------------------------------------------------------------------------------ helpers
    def vdir(self, code: str, n: int) -> Path:
        return self.s.data_dir / "versions" / code / f"v{n}"

    def rdir(self, rid: int) -> Path:
        r = self.db.one("SELECT code, n FROM rounds WHERE id=?", rid)
        return self.vdir(r["code"], r["n"]) / f"retour-{rid}"

    def _doc(self, code: str):
        return self.db.one("SELECT * FROM documents WHERE code=?", code)

    def _set_doc(self, code: str, status: str, message: str = "") -> None:
        with self.db.tx() as c:
            c.execute("UPDATE documents SET status=?, message=?, updated_at=? WHERE code=?", (status, message, now(), code))

    def _set_round(self, rid: int, **fields) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.db.tx() as c:
            c.execute(f"UPDATE rounds SET {cols} WHERE id=?", (*fields.values(), rid))

    def _remarkable_upload(self, pdf: Path, name: str) -> str:
        from . import remarkable
        if not remarkable.is_paired(self.s.data_dir):
            raise remarkable.RemarkableError("Tablette non jumelée : entrez le code dans la fenêtre de l'agent")
        folder = (self.s.remarkable_folder or "").strip()
        if not folder:  # root of « Mon reMarkable »: one document published, no search through the tablet
            return "racine de « Mon reMarkable »", remarkable.upload(self.s.data_dir, pdf, name)
        known = folder in remarkable._read_cfg(self.s.data_dir).get("folders", {})
        log.info("Envoi de « %s » vers la tablette%s", name, "" if known else
                 " (première fois : recherche du dossier parmi tous les documents de la tablette, quelques minutes)")
        try:
            return f"dossier « {folder} »", remarkable.upload_to_folder(self.s.data_dir, pdf, name, folder)
        except remarkable.SyncFormatError:
            return "racine de « Mon reMarkable »", remarkable.upload(self.s.data_dir, pdf, name)

    def master(self, code: str) -> Path:
        return self.s.docs_dir / self._doc(code)["docx_name"]

    # ------------------------------------------------------------------------------------------------ start
    def unregistered(self) -> list[str]:
        known = {r["docx_name"] for r in self.db.query("SELECT docx_name FROM documents")}
        return [f.name for f in sorted(self.s.docs_dir.glob("*.docx"))
                if not f.name.startswith("~$") and f.name not in known]

    def enroll(self, docx_name: str) -> str:
        path = self.s.docs_dir / docx_name
        if path.parent != self.s.docs_dir or not path.is_file():
            raise FileNotFoundError(docx_name)
        taken = {r["code"] for r in self.db.query("SELECT code FROM documents")}
        code = new_code(taken)
        with self.db.tx() as c:
            c.execute("INSERT INTO documents(code, docx_name, title, created_at, updated_at) VALUES (?,?,?,?,?)",
                      (code, docx_name, path.stem, now(), now()))
        log.info("Nouveau document %s → REV-%s", docx_name, code)
        self.send_version(code)
        return code

    def send_version(self, code: str, round_date: str | None = None) -> int:
        """Next version of the document: display copy (this round's changes shaded) → PDF → tablet."""
        doc = self._doc(code)
        master = self.master(code)
        if not master.exists():
            self._set_doc(code, "ERREUR", f"« {doc['docx_name']} » introuvable dans {self.s.docs_dir}")
            return doc["version"]
        n = doc["version"] + 1
        vdir = self.vdir(code, n)
        if vdir.exists():
            shutil.rmtree(vdir)
        vdir.mkdir(parents=True)
        try:
            display = vdir / "display.docx"
            make_display_copy(master, display, self.s.author if round_date else None, round_date, self.s.verify_author)
            paras = paragraph_texts(Document(str(display)).element.body)
            (vdir / "paras.json").write_text(json.dumps(paras, ensure_ascii=False), encoding="utf-8")
            self.exporter(display, vdir / "raw.pdf")
            pages = stamp.stamp(vdir / "raw.pdf", vdir / "sent.pdf", code, n)
            pagemap.save(pagemap.build(vdir / "sent.pdf", paras), vdir / "pagemap.json")
        except Exception as e:  # noqa: BLE001
            log.exception("version %s v%d", code, n)
            shutil.rmtree(vdir, ignore_errors=True)
            self._set_doc(code, "ERREUR", f"Préparation du PDF impossible : {e}")
            return doc["version"]
        name = pdf_name(code, n, doc["title"])
        with self.db.tx() as c:
            c.execute("INSERT INTO versions(code, n, pdf_name, pages, round_date, created_at) VALUES (?,?,?,?,?,?)",
                      (code, n, name, pages, round_date, now()))
            c.execute("UPDATE documents SET version=?, updated_at=? WHERE code=?", (n, now(), code))
        self.upload_version(code, n)
        return n

    def upload_version(self, code: str, n: int) -> bool:
        v = self.db.one("SELECT * FROM versions WHERE code=? AND n=?", code, n)
        try:
            where = self.uploader(self.vdir(code, n) / "sent.pdf", v["pdf_name"])
            where, rm_id = where if isinstance(where, tuple) else (where, None)
        except Exception as e:  # noqa: BLE001 — the tablet being unreachable never loses a version
            log.warning("envoi %s v%d : %s", code, n, e)
            with self.db.tx() as c:
                c.execute("UPDATE versions SET send_error=? WHERE code=? AND n=?", (str(e), code, n))
            self._set_doc(code, "A_ENVOYER", f"v{n} prête, pas encore sur la tablette : {e}")
            return False
        with self.db.tx() as c:
            c.execute("UPDATE versions SET sent_at=?, sent_where=?, send_error=NULL, rm_id=? WHERE code=? AND n=?",
                      (now(), where, rm_id or None, code, n))
        self._set_doc(code, "ENVOYE", f"v{n} sur la tablette ({where}) : à annoter")
        return True

    def retry_unsent(self) -> None:
        for d in self.db.query("SELECT code, version FROM documents WHERE status='A_ENVOYER'"):
            self.upload_version(d["code"], d["version"])

    # ------------------------------------------------------------------------------------------------ return
    def scan_inbox(self) -> None:
        """A PDF is taken once its size has not changed for two scans (Power Automate / OneDrive may still write it)."""
        if not self._inbox_ready():
            return
        for f in sorted(self.s.inbox_dir.glob("*.pdf")):
            try:
                st = f.stat()
            except OSError:
                continue
            key = str(f)
            size, mtime, count = self._seen.get(key, (-1, 0.0, 0))
            if (st.st_size, st.st_mtime) == (size, mtime):
                count += 1
            else:
                count = 0
            self._seen[key] = (st.st_size, st.st_mtime, count)
            if count >= 1 and st.st_size > 0:
                self._seen.pop(key, None)
                self.process_return(f)

    def _park(self, f: Path, sub: str, reason: str = "") -> None:
        d = self.s.inbox_dir / sub
        d.mkdir(exist_ok=True)
        dst = d / f.name
        if dst.exists():
            dst = d / f"{f.stem}-{int(time.time())}{f.suffix}"
        shutil.move(str(f), dst)
        if reason:
            dst.with_suffix(".erreur.txt").write_text(reason, encoding="utf-8")

    def _identify(self, f: Path) -> tuple[str, int] | None:
        hit = parse_name(f.name)
        if hit and self._doc(hit[0]):
            return hit
        try:
            pdf = pagemap.open_pdf(f)
            try:
                for i in range(len(pdf)):
                    ft = parse_footer(pagemap.page_text(pdf[i]))
                    if ft and self._doc(ft[0]):
                        return ft[0], ft[1]
            finally:
                pdf.close()
        except Exception:  # noqa: BLE001
            pass
        return None

    def process_return(self, f: Path, digest: str | None = None, keep: bool = False) -> int | None:
        """keep=True: a file built by the agent itself (« Récupérer de la tablette »), not taken from INBOX_DIR."""
        digest = digest or sha256(f)
        if digest in self._foreign:
            return None
        if self.db.one("SELECT id FROM rounds WHERE file_sha=?", digest):
            if not keep:
                self._park(f, "traites", "")
            return None
        found = self._identify(f)
        if not found or not self.db.one("SELECT 1 FROM versions WHERE code=? AND n=?", *found):
            # not a PDF of this loop: left where it is (the folder may be shared with another tool), looked at once
            if digest not in self._foreign:
                self._foreign.add(digest)
                log.info("PDF sans code REV laissé en place : %s", f.name)
            return None
        code, n = found
        with self.db.tx() as c:
            rid = c.execute("INSERT INTO rounds(code, n, file_name, file_sha, status, received_at) VALUES (?,?,?,?,?,?)",
                            (code, n, f.name, digest, "RECU", now())).lastrowid
        rdir = self.rdir(rid)
        rdir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, rdir / "returned.pdf")
        if not keep:
            self._park(f, "traites")
        log.info("Retour reçu : REV-%s v%d (tour %d)", code, n, rid)
        self.analyze_round(rid)
        return rid

    def analyze_round(self, rid: int) -> None:
        r = self.db.one("SELECT * FROM rounds WHERE id=?", rid)
        code, n = r["code"], r["n"]
        if self.claude is None:
            self._set_round(rid, status="ERREUR", message="IA indisponible : ni Claude Code installé, ni clé API")
            self._set_doc(code, "ERREUR", "Annotations reçues, mais Claude n'est pas disponible (installez Claude Code "
                                          "ou mettez une clé dans .env), puis « Relancer »")
            return
        self._set_doc(code, "TRAITEMENT", f"Lecture des annotations de la v{n}…")
        try:
            if hasattr(self.claude, "analyze"):  # whole-round engine (AI_ENGINE=ollama, app/vlm/engine.py)
                plan = self.claude.analyze(self.vdir(code, n), self.rdir(rid) / "returned.pdf", code, n, self.rdir(rid))
            else:
                plan = interpret.analyze(self.claude, self.vdir(code, n), self.rdir(rid) / "returned.pdf", code, n,
                                         self.rdir(rid))
        except LLMError as e:
            self._set_round(rid, status="ERREUR", message=str(e))
            self._set_doc(code, "ERREUR", f"Lecture des annotations impossible : {e}")
            return
        except Exception as e:  # noqa: BLE001
            log.exception("analyse du tour %d", rid)
            self._set_round(rid, status="ERREUR", message=f"{type(e).__name__}: {e}")
            self._set_doc(code, "ERREUR", "Lecture des annotations impossible (voir le journal)")
            return
        if not plan["edits"] and not plan["inserts"]:
            self._set_round(rid, status="SANS_ANNOTATION", marks=0)
            self._set_doc(code, "TERMINE", f"v{n} revenue sans annotation : révision terminée")
            return
        self._set_round(rid, status="A_APPLIQUER", marks=plan["marks"])
        self.apply_round(rid)

    def apply_round(self, rid: int) -> bool:
        r = self.db.one("SELECT * FROM rounds WHERE id=?", rid)
        code = r["code"]
        master = self.master(code)
        if not master.exists():
            self._set_round(rid, status="ERREUR", message="Word introuvable")
            self._set_doc(code, "ERREUR", f"« {master.name} » introuvable dans {self.s.docs_dir}")
            return False
        plan = json.loads((self.rdir(rid) / "plan.json").read_text(encoding="utf-8"))
        if file_busy(master):
            self._set_round(rid, status="ATTENTE_WORD")
            self._set_doc(code, "ATTENTE_WORD", f"Fermez « {master.name} » dans Word : {len(plan['edits'])} "
                                                f"opération(s) attendent")
            return False
        sent_paras = json.loads((self.vdir(code, r["n"]) / "paras.json").read_text(encoding="utf-8"))
        before = sha256(master)
        round_date = stamp_now()
        out = self.rdir(rid) / "result.docx"
        res = apply.apply_plan(master, out, sent_paras, plan, self.s.author, round_date, self.s.comment_author,
                               self.s.verify_author)
        if file_busy(master) or sha256(master) != before:  # opened or saved meanwhile: try again later
            self._set_round(rid, status="ATTENTE_WORD")
            self._set_doc(code, "ATTENTE_WORD", f"« {master.name} » a été ouvert ou modifié pendant l'écriture : "
                                                f"nouvel essai dès qu'il est fermé")
            return False
        backups.backup(master, self.s.data_dir / "backups", self.s.backup_keep)
        tmp = master.with_name(f".{master.stem}.rw-tmp.docx")
        shutil.copy2(out, tmp)
        os.replace(tmp, master)
        apply.save_outcome(res, self.rdir(rid) / "result.json")
        self._set_round(rid, status="APPLIQUE", applied=res.applied, comments=res.comments, verify=res.verify,
                        round_date=round_date, applied_at=now())
        log.info("Tour %d appliqué : %d modifications, %d commentaires, %d à vérifier", rid, res.applied, res.comments,
                 res.verify)
        self.send_version(code, round_date)
        return True

    def fetch_from_tablet(self, code: str, sync=None) -> int | None:
        """« Récupérer de la tablette »: the current version, as annotated on the tablet, through the same pipeline."""
        from . import remarkable, tablet_fetch as tf
        d = self._doc(code)
        n = d["version"]
        v = self.db.one("SELECT * FROM versions WHERE code=? AND n=?", code, n)
        if v is None or not v["sent_at"]:
            self._set_doc(code, d["status"], f"La v{n} n'est pas encore sur la tablette")
            return None
        if self.db.one("SELECT 1 FROM rounds WHERE code=? AND n=? AND status NOT IN ('ERREUR', 'REMPLACE')", code, n):
            self._set_doc(code, d["status"], f"La v{n} a déjà été traitée : annotez la version suivante")
            return None
        with self.db.tx() as c:  # a failed round of this version is replaced by this fetch
            c.execute("UPDATE rounds SET status='REMPLACE' WHERE code=? AND n=? AND status='ERREUR'", (code, n))
        self._set_doc(code, "TRAITEMENT", f"Récupération de la v{n} sur la tablette…")
        try:
            with remarkable._lock_sync:
                sync = sync or remarkable._Sync(self.s.data_dir)
                rm_id = v["rm_id"]
                if not rm_id:
                    log.info("Recherche de « %s » parmi les documents de la tablette (version envoyée avant la mise à jour)",
                             v["pdf_name"])
                    rm_id = tf.find_document(sync, Path(v["pdf_name"]).stem,
                                             (self.vdir(code, n) / "sent.pdf").stat().st_size)
                    if not rm_id:
                        raise tf.FetchError(f"« {Path(v['pdf_name']).stem} » introuvable sur la tablette")
                    with self.db.tx() as c:
                        c.execute("UPDATE versions SET rm_id=? WHERE code=? AND n=?", (rm_id, code, n))
                pages, fingerprint = tf.read_document(sync, rm_id)
        except (tf.FetchError, remarkable.RemarkableError) as e:
            self._set_doc(code, "ENVOYE", f"Récupération impossible : {e}")
            return None
        if not any(p.strokes for p in pages):
            self._set_doc(code, "ENVOYE", f"Aucune annotation sur la v{n} pour l'instant (« Terminer » si elle est bonne)")
            return None
        calib = self.calibration().get("sizes", {})
        dst = self.vdir(code, n) / f"tablette-{stamp_now().replace(':', '')}.pdf"
        tf.build_annotated_pdf(self.vdir(code, n) / "sent.pdf", pages, dst, self.s.rm_width, self.s.rm_height, calib)
        calib_tag = hashlib.sha256(json.dumps(calib, sort_keys=True).encode()).hexdigest()[:8]
        return self.process_return(dst, digest=f"tablette:{code}:{n}:{fingerprint}:{calib_tag}", keep=True)

    # ------------------------------------------------------------------------------------------------ calibration
    def calibration(self) -> dict:
        try:
            return json.loads((self.s.data_dir / "calibration.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_calibration(self, cal: dict) -> None:
        (self.s.data_dir / "calibration.json").write_text(json.dumps(cal, indent=1), encoding="utf-8")

    def calibration_send(self) -> None:
        """Calibration document (crosses) at the root of the tablet."""
        from . import remarkable, tablet_fetch as tf
        pdf = self.s.data_dir / "calibration" / "REV-CALIBRATION.pdf"
        tf.make_calibration_pdf(pdf)
        cal = self.calibration()
        try:
            cal["pending"] = remarkable.upload(self.s.data_dir, pdf, "Calibration révision.pdf")
            cal["message"] = "Document « Calibration révision » sur la tablette : un petit rond sur chaque croix des 2 pages"
        except remarkable.RemarkableError as e:
            cal["message"] = f"Envoi de la calibration impossible : {e}"
        self._save_calibration(cal)

    def calibration_read(self, sync=None) -> None:
        from . import remarkable, tablet_fetch as tf
        cal = self.calibration()
        if not cal.get("pending"):
            cal["message"] = "Envoyez d'abord le document de calibration"
            self._save_calibration(cal)
            return
        try:
            with remarkable._lock_sync:
                sync = sync or remarkable._Sync(self.s.data_dir)
                pages, _ = tf.read_document(sync, cal["pending"])
            done = []
            for p in pages:
                if p.source is None or p.source >= len(tf.CALIB_SIZES) or not p.strokes:
                    continue
                w, h = tf.CALIB_SIZES[p.source]
                cal.setdefault("sizes", {})[tf.size_key(w, h)] = tf.solve_calibration(p.strokes, w, h)
                done.append("Letter" if p.source == 0 else "A4")
            cal["message"] = (f"Calibration enregistrée ({', '.join(done)}). Les prochaines récupérations l'utilisent."
                              if done else "Aucun rond trouvé sur la calibration")
        except (tf.FetchError, remarkable.RemarkableError) as e:
            cal["message"] = str(e)
        self._save_calibration(cal)
        self.db_touch()

    def db_touch(self) -> None:
        with self.db.tx():
            pass

    def finish(self, code: str) -> None:
        self._set_doc(code, "TERMINE", "Révision terminée à la main")

    def retry_round(self, rid: int) -> None:
        r = self.db.one("SELECT status FROM rounds WHERE id=?", rid)
        if r is None:
            return
        if (self.rdir(rid) / "plan.json").exists() and r["status"] in ("A_APPLIQUER", "ATTENTE_WORD", "ERREUR"):
            self.apply_round(rid)
        else:
            self.analyze_round(rid)

    # ------------------------------------------------------------------------------------------------ worker
    def tick(self) -> None:
        if self.s.auto_send_new:
            for name in self.unregistered():
                try:
                    self.enroll(name)
                except Exception:  # noqa: BLE001
                    log.exception("inscription de %s", name)
        self.scan_inbox()
        for r in self.db.query("SELECT id FROM rounds WHERE status IN ('A_APPLIQUER','ATTENTE_WORD') ORDER BY id"):
            self.apply_round(r["id"])
        if time.monotonic() - self._last_send_retry > 120:
            self._last_send_retry = time.monotonic()
            self.retry_unsent()
