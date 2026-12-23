"""SQLite access: one connection per operation (WAL, busy_timeout), writes inside tx()."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

_SCHEMA = Path(__file__).with_name("schema.sql")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        c = self.connect()
        try:
            c.executescript(_SCHEMA.read_text(encoding="utf-8"))
            if "archived_at" not in {r["name"] for r in c.execute("PRAGMA table_info(documents)")}:  # before 2026-12-16
                c.execute("ALTER TABLE documents ADD COLUMN archived_at TEXT")
                # what the old « Terminer » button had closed goes to the archives
                c.execute("UPDATE documents SET archived_at=updated_at WHERE status='TERMINE' "
                          "AND message='Révision terminée à la main'")
        finally:
            c.close()

    def connect(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=5000")
        c.execute("PRAGMA foreign_keys=ON")
        return c

    @contextmanager
    def tx(self):
        c = self.connect()
        try:
            c.execute("BEGIN IMMEDIATE")
            yield c
            c.execute("UPDATE changes SET n = n + 1")
            c.execute("COMMIT")
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        finally:
            c.close()

    def query(self, sql: str, *args) -> list[sqlite3.Row]:
        c = self.connect()
        try:
            return c.execute(sql, args).fetchall()
        finally:
            c.close()

    def one(self, sql: str, *args) -> sqlite3.Row | None:
        rows = self.query(sql, *args)
        return rows[0] if rows else None

    def change_counter(self) -> int:
        return self.one("SELECT n FROM changes")["n"]
