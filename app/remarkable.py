"""Send a PDF/EPUB to the reMarkable cloud (unofficial API, reverse-engineered; may break with a reMarkable update).

Pairing (once): the user gets an 8-character code at https://my.remarkable.com/device/desktop/connect and types it
in the app → device token (does not expire) stored in data/remarkable.json (never committed, never logged).
Each send: device token → session token (cached in memory, renewed on 401) → POST doc/v2/files.
The document lands at the root of « Mon reMarkable » (this endpoint has no folder field).
Endpoints as used by rmapi-js (github.com/erikbrinkman/rmapi-js, src/index.ts and src/raw.ts).
"""
from __future__ import annotations

import base64
import json
import logging
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

log = logging.getLogger(__name__)

AUTH_HOST = "https://webapp-prod.cloud.remarkable.engineering"
UPLOAD_HOSTS = ("https://internal.cloud.remarkable.com", "https://eu.tectonic.remarkable.com")
MIME = {".pdf": "application/pdf", ".epub": "application/epub+zip"}
CONNECT_URL = "https://my.remarkable.com/device/desktop/connect"
_lock = threading.Lock()
_session: dict[str, str] = {}  # device token → session token


class RemarkableError(Exception):
    pass


class UncertainUpload(RemarkableError):
    """The file was sent but the answer was lost: it may be on the tablet already. Never sent again by itself."""


class SyncFormatError(RemarkableError):
    """The cloud's folder index uses a format this app cannot read (the root upload does not need it)."""


def _token_file(data_dir: Path) -> Path:
    return data_dir / "remarkable.json"


def is_paired(data_dir: Path) -> bool:
    return _token_file(data_dir).exists()


def _device_token(data_dir: Path) -> str:
    try:
        return json.loads(_token_file(data_dir).read_text(encoding="utf-8"))["device_token"]
    except (OSError, ValueError, KeyError) as e:
        raise RemarkableError("Tablette non jumelée") from e


def pair(data_dir: Path, code: str, client: httpx.Client | None = None) -> None:
    code = (code or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9]{8}", code):
        raise RemarkableError("Le code doit avoir 8 caractères (lettres et chiffres).")
    device_id = str(uuid.uuid4())
    c = client or httpx.Client(timeout=30)
    try:
        r = c.post(f"{AUTH_HOST}/token/json/2/device/new", headers={"Authorization": "Bearer"},
                   json={"code": code, "deviceDesc": "desktop-windows", "deviceID": device_id})
    except httpx.HTTPError as e:
        raise RemarkableError(f"Connexion au nuage reMarkable impossible : {type(e).__name__}") from e
    if r.status_code != 200 or not r.text.strip():
        raise RemarkableError(f"Jumelage refusé (HTTP {r.status_code}) : code expiré ou déjà utilisé ?")
    p = _token_file(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"device_token": r.text.strip(), "device_id": device_id,
                               "paired_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}), encoding="utf-8")
    tmp.replace(p)


def unpair(data_dir: Path) -> None:
    """Forget the device locally (the device can also be removed at my.remarkable.com)."""
    _token_file(data_dir).unlink(missing_ok=True)
    _session.clear()


def _session_token(c: httpx.Client, device: str, renew: bool = False) -> str:
    with _lock:
        if not renew and device in _session:
            return _session[device]
    try:
        r = c.post(f"{AUTH_HOST}/token/json/2/user/new", headers={"Authorization": f"Bearer {device}"})
    except httpx.HTTPError as e:
        raise RemarkableError(f"Connexion au nuage reMarkable impossible : {type(e).__name__}") from e
    if r.status_code != 200 or not r.text.strip():
        raise RemarkableError(f"Session reMarkable refusée (HTTP {r.status_code}) : jumelez de nouveau la tablette.")
    with _lock:
        _session[device] = r.text.strip()
        return _session[device]


def upload(data_dir: Path, path: Path, name: str, client: httpx.Client | None = None) -> str:
    """Upload one PDF/EPUB; returns the reMarkable document id."""
    mime = MIME.get(Path(name).suffix.lower())
    if mime is None:
        raise RemarkableError("La reMarkable n'accepte que les PDF et EPUB.")
    visible = Path(name).stem or "Document"
    data = path.read_bytes()
    log.info("Envoi « %s » (%s, %d Ko) à la racine", visible, Path(name).suffix.lower()[1:], len(data) // 1024)
    device = _device_token(data_dir)
    c = client or httpx.Client(timeout=120)
    meta = base64.b64encode(json.dumps({"file_name": visible}, ensure_ascii=False).encode("utf-8")).decode("ascii")
    last = ""
    for renew in (False, True):
        token = _session_token(c, device, renew)
        for host in UPLOAD_HOSTS:
            try:
                r = c.post(f"{host}/doc/v2/files", content=data, headers={
                    "Authorization": f"Bearer {token}", "Content-Type": mime, "rm-meta": meta, "rm-source": "RoR-Browser"})
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:  # nothing reached the server: the other host
                last = f"{type(e).__name__}"
                continue
            except httpx.HTTPError as e:  # sent, answer lost: a second POST could make a second copy
                raise UncertainUpload("Envoi à la tablette incertain (réponse perdue) : vérifiez la tablette avant de "
                                      f"renvoyer ({type(e).__name__})") from e
            if r.status_code in (200, 201):
                try:
                    doc = str(r.json().get("docID", ""))
                except ValueError:
                    doc = ""
                log.info("Envoi réussi (envoi simple) → %s", doc or "?")
                return doc
            last = f"HTTP {r.status_code}"
            log.warning("Envoi simple : %s sur %s", last, host)
            if r.status_code == 401:
                break  # renew the session token, then retry
            if r.status_code not in (404, 405):
                raise RemarkableError(f"Envoi refusé par le nuage reMarkable ({last}).")
    raise RemarkableError(f"Envoi vers la reMarkable impossible ({last}).")


# ---------------------------------------------------------------------------------------------------------------------
# Sync API (needed to put a document in a folder): the cloud is a store of files addressed by SHA-256; a document is an
# index of its files (.content, .metadata, .pagedata, .pdf); the root index lists every document and folder; publishing
# = upload every new file, then the new root index, then PUT the root hash with the generation read before (the cloud
# refuses it if anything changed meanwhile: we re-read the root and try again). Same steps as rmapi-js putPdf/putFolder.
# Nothing is ever deleted: new entries are added to the root, and move_document rewrites one field (parent) of a document.
SYNC_HOST = "https://eu.tectonic.remarkable.com"
FOLDER_TYPE = "80000000"


class GenerationConflict(RemarkableError):
    pass


def _crc32c(data: bytes) -> int:
    t = _CRC_TABLE
    crc = 0xFFFFFFFF
    for b in data:
        crc = t[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return crc ^ 0xFFFFFFFF


def _make_crc_table() -> list[int]:
    out = []
    for n in range(256):
        c = n
        for _ in range(8):
            c = (c >> 1) ^ 0x82F63B78 if c & 1 else c >> 1
        out.append(c)
    return out


_CRC_TABLE = _make_crc_table()


def _js(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class _Sync:
    def __init__(self, data_dir: Path, client: httpx.Client | None = None):
        self.data_dir = data_dir
        self.device = _device_token(data_dir)
        self.c = client or httpx.Client(timeout=120)
        self.token = _session_token(self.c, self.device)
        self.schema = 3  # index format of the account (3 or 4), read with the root
        self.meta_cache_path = data_dir / "cache" / "remarkable_meta.json"
        try:
            self.meta_cache: dict[str, dict] = json.loads(self.meta_cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.meta_cache = {}

    def _req(self, method: str, path: str, **kw) -> httpx.Response:
        for renew in (False, True):
            if renew:
                self.token = _session_token(self.c, self.device, renew=True)
            headers = {"Authorization": f"Bearer {self.token}", **kw.pop("headers", {})}
            try:
                r = self.c.request(method, f"{SYNC_HOST}{path}", headers=headers, **kw)
            except httpx.HTTPError as e:
                raise RemarkableError(f"Connexion au nuage reMarkable impossible : {type(e).__name__}") from e
            if r.status_code == 401 and not renew:
                kw["headers"] = {k: v for k, v in headers.items() if k != "Authorization"}
                continue
            if method == "PUT":  # the same steps as the phone's journal
                what = "racine (publication)" if path.endswith("/root") else f"fichier {path.rsplit('/', 1)[-1][:8]}…"
                log.info("PUT %s : HTTP %s", what, r.status_code)
            if r.status_code >= 400:
                log.warning("Nuage reMarkable : %s %s → HTTP %s %s", method, path.split("?")[0], r.status_code, r.text[:120])
                if r.status_code == 412 or "precondition failed" in r.text.lower():
                    raise GenerationConflict("generation")
                raise RemarkableError(f"Nuage reMarkable : HTTP {r.status_code} sur {path.split('/')[2] if path.count('/') > 1 else path}")
            return r
        raise RemarkableError("Session reMarkable refusée")

    # -- reading
    def root(self) -> tuple[str, int]:
        d = self._req("GET", "/sync/v4/root").json()
        if d.get("schemaVersion") not in (3, 4):
            raise SyncFormatError(f"Format du nuage reMarkable non pris en charge (schéma {d.get('schemaVersion')})")
        if not getattr(self, "_schema_said", False):
            self._schema_said = True
            log.info("Nuage : index au schéma %s", d["schemaVersion"])
        self.schema = int(d["schemaVersion"])
        return d["hash"], int(d["generation"])

    def get(self, h: str, name: str = "") -> bytes:
        if not re.fullmatch(r"[0-9a-f]{64}", h):
            raise RemarkableError("Index reMarkable invalide")
        # the cloud wants the file's name too (rm-filename), like rmapi-js getHash
        return self._req("GET", f"/sync/v3/files/{h}", headers={"rm-filename": name} if name else {}).content

    def entries(self, h: str, index_id: str = "root") -> list[list[str]]:
        text = self.get(h, f"{index_id}.docSchema").decode("utf-8")
        version, *lines = text.rstrip("\n").split("\n")
        if version not in ("3", "4"):
            raise SyncFormatError(f"Format d'index reMarkable non pris en charge ({version})")
        count = None
        if version == "4":  # 2nd line « 0:<id or .>:<entries>:<total size> »
            info = lines.pop(0).split(":") if lines else []
            if len(info) != 4 or info[0] != "0":
                raise SyncFormatError("En-tête d'index reMarkable (schéma 4) mal formé")
            count = int(info[2])
        out = []
        for line in lines:
            if not line.strip():  # as the phone (Remarkable.java): an empty line is not an entry
                continue
            parts = line.split(":")
            if len(parts) != 5:
                raise RemarkableError("Ligne d'index reMarkable mal formée")
            out.append(parts)  # hash, type, id, subfiles, size
        if count is not None and count != len(out):
            raise SyncFormatError("Index reMarkable incomplet (schéma 4)")
        return out

    def meta(self, entry_hash: str, entry_id: str = "") -> dict:
        """visibleName / parent / type of a document or folder (cached by hash: a hash never changes content)."""
        if entry_hash not in self.meta_cache:
            m = next((e for e in self.entries(entry_hash, entry_id) if e[2].endswith(".metadata")), None)
            md = json.loads(self.get(m[0], m[2])) if m else {}
            self.meta_cache[entry_hash] = {k: md.get(k) for k in ("visibleName", "parent", "type", "deleted")}
        return self.meta_cache[entry_hash]

    def save_cache(self) -> None:
        self.meta_cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.meta_cache_path.write_text(json.dumps(self.meta_cache), encoding="utf-8")

    # -- writing
    def put_file(self, file_id: str, data: bytes) -> list[str]:
        import hashlib
        h = hashlib.sha256(data).hexdigest()
        crc = base64.b64encode(_crc32c(data).to_bytes(4, "big")).decode("ascii")
        self._req("PUT", f"/sync/v3/files/{h}", content=data, headers={"rm-filename": file_id, "x-goog-hash": f"crc32c={crc}"})
        return [h, "0", file_id, "0", str(len(data))]

    def put_index(self, index_id: str, entries: list[list[str]]) -> list[str]:
        import hashlib
        entries = sorted(entries, key=lambda e: e[2])
        size = sum(int(e[4]) for e in entries)
        if self.schema == 4:  # like rmapi-js putEntries: header line, type 0 everywhere, hash of the file itself
            body = (f"4\n0:{'.' if index_id == 'root' else index_id}:{len(entries)}:{size}\n"
                    + "".join(":".join([e[0], "0", *e[2:]]) + "\n" for e in entries)).encode("utf-8")
            h = hashlib.sha256(body).hexdigest()
        else:  # schema 3: hash of the concatenated child hashes
            body = ("3\n" + "".join(":".join(e) + "\n" for e in entries)).encode("utf-8")
            h = hashlib.sha256(b"".join(bytes.fromhex(e[0]) for e in entries)).hexdigest()
        crc = base64.b64encode(_crc32c(body).to_bytes(4, "big")).decode("ascii")
        self._req("PUT", f"/sync/v3/files/{h}", content=body,
                  headers={"rm-filename": f"{index_id}.docSchema", "x-goog-hash": f"crc32c={crc}"})
        return [h, "0" if self.schema == 4 else FOLDER_TYPE, index_id, str(len(entries)), str(size)]

    def publish(self, new_entry: list[str]) -> None:
        """Add one entry to the root index; on a generation conflict, re-read the root and try again."""
        for _ in range(4):
            root_hash, gen = self.root()
            entries = [e for e in self.entries(root_hash) if e[2] != new_entry[2]] + [new_entry]
            new_root = self.put_index("root", entries)
            try:
                self._put_root(new_root[0], gen)
                return
            except GenerationConflict:
                continue
        raise RemarkableError("Le nuage reMarkable a changé pendant l'envoi : réessayez.")

    def move_document(self, doc_id: str, parent: str, drop: tuple[str, ...] = ()) -> bool:
        """Change the folder of one document (like rmapi-js move): only `parent` of its .metadata is rewritten, its other
        files (PDF, pages, pen strokes) are the ones live at that moment. False if it is already there. On a generation
        conflict everything is read again: pen strokes synced meanwhile are never replaced by an older copy."""
        meta_name = f"{doc_id}.metadata"
        for _ in range(4):
            root_hash, gen = self.root()
            root_entries = self.entries(root_hash)
            live = next((e for e in root_entries if e[2] == doc_id), None)
            if live is None:
                raise RemarkableError("document introuvable sur la tablette")
            files = self.entries(live[0], doc_id)
            old = next((e for e in files if e[2] == meta_name), None)
            if old is None:
                raise RemarkableError("document de la tablette incomplet (pas de .metadata)")
            try:
                md = json.loads(self.get(old[0], meta_name))
            except ValueError as e:
                raise RemarkableError("description du document illisible") from e
            if not isinstance(md, dict) or md.get("type") != "DocumentType":
                raise RemarkableError("description du document inattendue")
            if md.get("deleted") or md.get("parent") == "trash":
                raise RemarkableError("le document est dans la corbeille de la tablette")
            if md.get("parent") == parent:
                return False
            md["parent"] = parent
            md["lastModified"] = str(int(datetime.now(timezone.utc).timestamp() * 1000))  # the move wins over an older copy
            for k in drop:  # e.g. « source »: the calendar link of a meeting notebook goes to its annotated copy
                md.pop(k, None)
            new_files = [self.put_file(meta_name, _js(md)) if e is old else e for e in files]
            new_entry = self.put_index(doc_id, new_files)
            new_root = self.put_index("root", [new_entry if e is live else e for e in root_entries])
            try:
                self._put_root(new_root[0], gen)
                return True
            except GenerationConflict:
                continue
        raise RemarkableError("Le nuage reMarkable a changé pendant le déplacement : réessayez.")

    def replace_pdf(self, doc_id: str, data: bytes, plan) -> list[tuple[str, int | None]]:
        """New PDF for a document made here, keeping its pen strokes: `plan(old_order)` gets the live pages
        [(page id, page of the old PDF or None)] and returns the new order [(page id, page of the new PDF or None)];
        a page id kept keeps its strokes (its .rm file is reused as is), a new id is a blank page. Like rmapi
        « put --content-only ». Retried on a generation conflict, re-reading everything (strokes synced meanwhile kept).
        Raises SyncFormatError when the document is not as expected (the caller then sends a new document instead)."""
        from .revision.tablet_fetch import page_order
        for _ in range(4):
            root_hash, gen = self.root()
            root_entries = self.entries(root_hash)
            live = next((e for e in root_entries if e[2] == doc_id), None)
            if live is None:
                raise RemarkableError("document introuvable sur la tablette")
            files = self.entries(live[0], doc_id)
            by = {f[2]: f for f in files}
            if f"{doc_id}.content" not in by or f"{doc_id}.metadata" not in by or f"{doc_id}.pdf" not in by:
                raise SyncFormatError("document de la tablette incomplet")
            try:
                content = json.loads(self.get(by[f"{doc_id}.content"][0], f"{doc_id}.content"))
                md = json.loads(self.get(by[f"{doc_id}.metadata"][0], f"{doc_id}.metadata"))
            except ValueError as e:
                raise SyncFormatError("description du document illisible") from e
            if md.get("deleted") or md.get("parent") == "trash":
                raise RemarkableError("le document est dans la corbeille de la tablette")
            before = page_order(content)
            order = plan(before)
            n_pdf = 1 + max([r for _, r in order if r is not None] or [-1])
            content = _content_with_pages(content, order, n_pdf, len(data))
            md["lastModified"] = str(int(datetime.now(timezone.utc).timestamp() * 1000))
            kept = {pid for pid, _ in order}
            lost = [pid for pid, _ in before if pid not in kept and f"{doc_id}/{pid}.rm" in by]
            if lost:  # never drop writing: the caller archives this one and sends a new document
                raise SyncFormatError(f"{len(lost)} page(s) écrite(s) sans place dans la nouvelle version")
            new_files = []
            for f in files:
                fid = f[2]
                if fid == f"{doc_id}.pdf":
                    new_files.append(self.put_file(fid, data))
                elif fid == f"{doc_id}.content":
                    new_files.append(self.put_file(fid, _js(content)))
                elif fid == f"{doc_id}.metadata":
                    new_files.append(self.put_file(fid, _js(md)))
                elif fid.startswith(f"{doc_id}.thumbnails/"):
                    continue  # pictures of the old pages: the tablet draws them again
                elif fid.startswith(f"{doc_id}/") and fid.endswith(".rm") and fid[len(doc_id) + 1:-3] not in kept:
                    continue
                else:
                    new_files.append(f)
            new_entry = self.put_index(doc_id, new_files)
            new_root = self.put_index("root", [new_entry if e is live else e for e in root_entries])
            try:
                self._put_root(new_root[0], gen)
                return order
            except GenerationConflict:
                continue
        raise RemarkableError("Le nuage reMarkable a changé pendant la mise à jour : réessayez.")

    def _put_root(self, root_hash: str, gen: int) -> None:
        self._req("PUT", "/sync/v3/root", content=json.dumps({"hash": root_hash, "generation": gen, "broadcast": True}),
                  headers={"Content-Type": "text/plain;charset=UTF-8"})

    def put_folder(self, name: str, parent: str) -> str:
        fid = str(uuid.uuid4())
        now = str(int(datetime.now(timezone.utc).timestamp() * 1000))
        files = [self.put_file(f"{fid}.content", _js({"tags": []})),
                 self.put_file(f"{fid}.metadata", _js({"lastModified": now, "createdTime": now, "parent": parent,
                                                       "pinned": False, "type": "CollectionType", "visibleName": name}))]
        self.publish(self.put_index(fid, files))
        return fid

    def put_document(self, name: str, data: bytes, file_type: str, parent: str) -> str:
        did = str(uuid.uuid4())
        now = str(int(datetime.now(timezone.utc).timestamp() * 1000))
        metadata = {"parent": parent, "pinned": False, "lastModified": now, "createdTime": now, "type": "DocumentType",
                    "visibleName": name, "lastOpened": "0", "lastOpenedPage": 0}
        content = {"coverPageNumber": -1, "documentMetadata": {}, "extraMetadata": {}, "lineHeight": -1, "margins": 125,
                   "orientation": "portrait", "fileType": file_type, "formatVersion": 1, "tags": [], "fontName": "",
                   "textAlignment": "justify", "textScale": 1, "zoomMode": "bestFit",
                   # like rmapi-js: one fake page, the tablet recounts the pages when it opens the file
                   "originalPageCount": 1, "pageCount": 1, "pageTags": [], "pages": [str(uuid.uuid4())],
                   "redirectionPageMap": [0], "sizeInBytes": str(len(data))}
        files = [self.put_file(f"{did}.content", _js(content)), self.put_file(f"{did}.metadata", _js(metadata)),
                 self.put_file(f"{did}.pagedata", b"\n"), self.put_file(f"{did}.{file_type}", data)]
        self.publish(self.put_index(did, files))
        return did

    def get_pdf(self, doc_id: str) -> bytes:
        """The PDF of a document (read only): to see the pages of a sheet the phone built."""
        root_hash, _ = self.root()
        live = next((e for e in self.entries(root_hash) if e[2] == doc_id), None)
        if live is None:
            raise RemarkableError("document introuvable sur la tablette")
        f = next((x for x in self.entries(live[0], doc_id) if x[2] == f"{doc_id}.pdf"), None)
        if f is None:
            raise SyncFormatError("document sans PDF")
        return self.get(f[0], f[2])

    def find_sheet(self, day: str) -> tuple[str, str] | None:
        """A daily sheet sent by the phone for `day` (« agentSheetDay » in its .content, at the root, not in the trash):
        (document id, version prepared by the PC) or None. Names read from the cache, .content only for « Agenda - »."""
        root_hash, _ = self.root()
        out = None
        for h, _typ, eid, _sub, _size in self.entries(root_hash):
            m = self.meta(h, eid)
            if m.get("type") != "DocumentType" or m.get("deleted") or m.get("parent") not in ("", None) \
                    or not str(m.get("visibleName") or "").startswith("Agenda - "):
                continue
            files = {f[2]: f[0] for f in self.entries(h, eid)}
            c = files.get(f"{eid}.content")
            try:
                extra = (json.loads(self.get(c, f"{eid}.content")) or {}).get("extraMetadata") or {} if c else {}
            except ValueError:
                continue
            if extra.get("agentSheetDay") == day:
                out = (eid, str(extra.get("agentSheetVersion") or ""))
        self.save_cache()
        return out

    def folder_id(self, path: str) -> str:
        """Id of the folder path (e.g. « Récents/taches ») from the root, created where missing. Accents and case ignored."""
        def key(s: str) -> str:
            import unicodedata
            return "".join(ch for ch in unicodedata.normalize("NFD", (s or "").strip().lower()) if not unicodedata.combining(ch))
        cfg = _read_cfg(self.data_dir)
        root_hash, _ = self.root()
        entries = self.entries(root_hash)
        cached = cfg.get("folders", {}).get(path)
        live = {e[2]: e[0] for e in entries}
        def alive(eid: str) -> bool:  # the folder and all its parents up to the root: none in the trash
            for _ in range(20):
                if eid == "":
                    return True
                if eid == "trash" or eid not in live:
                    return False
                m = self.meta(live[eid], eid)
                if m.get("deleted"):
                    return False
                eid = m.get("parent") or ""
            return False
        if cached and alive(cached):
            return cached
        folders = []
        for h, typ, eid, _sub, _size in entries:
            m = self.meta(h, eid)
            if m.get("type") == "CollectionType" and not m.get("deleted") and m.get("parent") != "trash":
                folders.append((eid, m.get("parent") or "", m.get("visibleName") or ""))
        self.save_cache()
        parent = ""
        for part in [p for p in path.split("/") if p.strip()]:
            found = next((fid for fid, par, nm in folders if par == parent and key(nm) == key(part)), None)
            parent = found or self.put_folder(part.strip(), parent)
        cfg.setdefault("folders", {})[path] = parent
        _write_cfg(self.data_dir, cfg)
        return parent


def _frac_index(i: int) -> str:
    """Sortable page position of the .content (« ba », « bb », …, « bz », « ca », …), like the tablet's own."""
    s, i = "", i + 26  # two letters at least, starting at « ba »
    while i:
        i, r = divmod(i, 26)
        s = chr(97 + r) + s
    return s


def _content_with_pages(content: dict, order: list[tuple[str, int | None]], n_pdf: int, size: int) -> dict:
    """The .content with a new page list (both formats: cPages of the tablet 3.x, or pages + redirectionPageMap)."""
    content = json.loads(json.dumps(content))
    content["originalPageCount"] = n_pdf
    content["pageCount"] = len(order)
    content["sizeInBytes"] = str(size)
    cp = content.get("cPages")
    if isinstance(cp, dict) and isinstance(cp.get("pages"), list):
        stamps = [0]
        for p in cp["pages"]:
            for v in p.values():
                if isinstance(v, dict) and isinstance(v.get("timestamp"), str) and ":" in v["timestamp"]:
                    try:
                        stamps.append(int(v["timestamp"].split(":")[1]))
                    except ValueError:
                        pass
        ts = f"1:{max(stamps) + 1}"
        old = {p.get("id"): p for p in cp["pages"]}
        pages = []
        for i, (pid, redir) in enumerate(order):
            p = dict(old.get(pid) or {"id": pid})
            p["idx"] = {"timestamp": ts, "value": _frac_index(i)}
            if redir is None:
                p.pop("redir", None)
            else:
                p["redir"] = {"timestamp": ts, "value": redir}
            p.pop("deleted", None)
            pages.append(p)
        cp["pages"] = pages
        cp["original"] = {"timestamp": ts, "value": n_pdf}
        content.pop("pages", None)
        content.pop("redirectionPageMap", None)
    elif "cPages" in content:
        raise SyncFormatError("Format des pages du document inconnu")
    else:
        content["pages"] = [pid for pid, _ in order]
        content["redirectionPageMap"] = [-1 if r is None else r for _, r in order]
    return content


def _read_cfg(data_dir: Path) -> dict:
    try:
        return json.loads(_token_file(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_cfg(data_dir: Path, cfg: dict) -> None:
    p = _token_file(data_dir)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg), encoding="utf-8")
    tmp.replace(p)


def upload_to_folder(data_dir: Path, path: Path, name: str, folder: str, client: httpx.Client | None = None) -> str:
    """Put one PDF/EPUB in a folder of the tablet (path from the root, created if missing); returns the document id."""
    ext = Path(name).suffix.lower()
    if ext not in MIME:
        raise RemarkableError("La reMarkable n'accepte que les PDF et EPUB.")
    with _lock_sync:
        data = path.read_bytes()
        log.info("Envoi « %s » (%s, %d Ko) dans « %s »", Path(name).stem, ext[1:], len(data) // 1024, folder or "racine")
        s = _Sync(data_dir, client)
        parent = s.folder_id(folder)
        did = s.put_document(Path(name).stem or "Document", data, ext[1:], parent)
        log.info("Envoi réussi (API sync, schéma %s) → %s", getattr(s, "schema", "?"), did)
        return did


_lock_sync = threading.Lock()  # one publish at a time from this app
