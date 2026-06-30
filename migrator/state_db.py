"""Resumable migration state tracking via SQLite.

Every source file gets one row. Re-running the tool skips anything already
marked 'done', so an interrupted full-org migration can simply be re-run.
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    source_id TEXT PRIMARY KEY,
    source_owner TEXT,
    target_owner TEXT,
    name TEXT,
    mime_type TEXT,
    source_parent TEXT,
    target_id TEXT,
    target_parent TEXT,
    status TEXT,           -- pending | folder_created | copied | perms_done | comments_done | done | error | skipped
    error TEXT,
    updated_at REAL
);
CREATE INDEX IF NOT EXISTS idx_status ON files(status);

CREATE TABLE IF NOT EXISTS folder_map (
    source_folder_id TEXT PRIMARY KEY,
    target_folder_id TEXT
);
"""


class StateDB:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    @contextmanager
    def cursor(self):
        cur = self.conn.cursor()
        try:
            yield cur
            self.conn.commit()
        finally:
            cur.close()

    def upsert_file(self, **fields):
        fields.setdefault("status", "pending")
        fields["updated_at"] = time.time()
        cols = ", ".join(fields.keys())
        placeholders = ", ".join("?" for _ in fields)
        updates = ", ".join(f"{k}=excluded.{k}" for k in fields if k != "source_id")
        with self.cursor() as cur:
            cur.execute(
                f"INSERT INTO files ({cols}) VALUES ({placeholders}) "
                f"ON CONFLICT(source_id) DO UPDATE SET {updates}",
                list(fields.values()),
            )

    def get_file(self, source_id: str):
        with self.cursor() as cur:
            cur.execute("SELECT * FROM files WHERE source_id=?", (source_id,))
            row = cur.fetchone()
            if not row:
                return None
            cols = [d[0] for d in cur.description]
            return dict(zip(cols, row))

    def is_done(self, source_id: str) -> bool:
        f = self.get_file(source_id)
        return bool(f and f["status"] == "done")

    def set_folder_mapping(self, source_folder_id: str, target_folder_id: str):
        with self.cursor() as cur:
            cur.execute(
                "INSERT INTO folder_map (source_folder_id, target_folder_id) "
                "VALUES (?, ?) ON CONFLICT(source_folder_id) DO UPDATE SET "
                "target_folder_id=excluded.target_folder_id",
                (source_folder_id, target_folder_id),
            )

    def get_target_folder(self, source_folder_id: str):
        with self.cursor() as cur:
            cur.execute(
                "SELECT target_folder_id FROM folder_map WHERE source_folder_id=?",
                (source_folder_id,),
            )
            row = cur.fetchone()
            return row[0] if row else None

    def summary(self):
        with self.cursor() as cur:
            cur.execute("SELECT status, COUNT(*) FROM files GROUP BY status")
            return dict(cur.fetchall())
