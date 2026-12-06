"""SQLite persistence: draft and published snapshot live in separate rows.

Keeping them apart means an editor can never write into what students read,
and a publish is a single locked copy of the latest saved draft.
"""

from __future__ import annotations

import copy
import json
import sqlite3
import threading
from pathlib import Path
from typing import Callable


def new_draft(state: dict) -> dict:
    """Strip the current published snapshot from an edited draft."""
    draft = copy.deepcopy(state)
    draft["published"] = None
    return draft


class Store:
    """One-writer, many-reader JSON document store backed by SQLite.

    The draft and the published snapshot are separate rows: an editor saves
    only the draft, and a publish copies the *latest saved draft* into the
    published row under one lock.  Edits that happen while a publish is in
    flight therefore stay in the draft and never leak into what students see.
    """

    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS documents ("
                " id TEXT PRIMARY KEY,"
                " state TEXT NOT NULL,"
                " updated_at TEXT NOT NULL"
                ")"
            )
            conn.commit()
            self._migrate_legacy(conn)

    def _migrate_legacy(self, conn: sqlite3.Connection) -> None:
        """Older schema used one ``workspace`` row (id=1) for draft+published."""
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if "workspace" not in tables:
            return
        row = conn.execute("SELECT state FROM workspace LIMIT 1").fetchone()
        if row is not None:
            old = json.loads(row["state"])
            draft = new_draft(old)
            self._write(conn, "draft", draft)
            if old.get("published"):
                self._write(conn, "published", old["published"])
        conn.execute("DROP TABLE workspace")
        conn.commit()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _read(self, conn: sqlite3.Connection, key: str) -> dict | None:
        row = conn.execute(
            "SELECT state FROM documents WHERE id = ?", (key,)
        ).fetchone()
        return json.loads(row["state"]) if row else None

    def _write(self, conn: sqlite3.Connection, key: str, value: dict) -> None:
        conn.execute(
            "INSERT INTO documents (id, state, updated_at) "
            "VALUES (?, ?, datetime('now')) "
            "ON CONFLICT(id) DO UPDATE SET state = excluded.state, "
            "updated_at = excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    def load(self) -> dict | None:
        """The editable draft (published snapshot removed)."""
        with self._lock, self._connect() as conn:
            return self._read(conn, "draft")

    def load_published(self) -> dict | None:
        with self._lock, self._connect() as conn:
            return self._read(conn, "published")

    def write_published(self, snapshot: dict | None) -> None:
        with self._lock, self._connect() as conn:
            if snapshot is None:
                conn.execute("DELETE FROM documents WHERE id = ?", ("published",))
            else:
                self._write(conn, "published", snapshot)
            conn.commit()

    def save(self, state: dict) -> None:
        with self._lock, self._connect() as conn:
            self._write(conn, "draft", new_draft(state))
            conn.commit()

    def edit(self, mutator: Callable[[dict], object],
             seed: Callable[[], dict] | None = None) -> tuple[dict, object]:
        """Load the draft, apply ``mutator`` and save it under one lock.

        Returns ``(draft, mutator_result)``.  If the mutator raises, nothing
        is written and the exception propagates.
        """
        with self._lock, self._connect() as conn:
            draft = self._read(conn, "draft")
            if draft is None:
                if seed is None:
                    raise KeyError("还没有草稿")
                draft = seed()
            result = mutator(draft)
            self._write(conn, "draft", new_draft(draft))
            conn.commit()
            return draft, result

    def draft_meta(self) -> dict:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT updated_at FROM documents WHERE id = ?", ("draft",)
            ).fetchone()
        return {"saved_at": row["updated_at"] if row else None}

    def publish(self, builder: Callable[[dict], dict]) -> dict:
        """Snapshot the latest saved draft and store it atomically.

        ``builder(draft)`` returns the snapshot; it runs while holding the
        store lock so no edit can slip between the snapshot and the write.
        Raises whatever ``builder`` raises, leaving the previous published
        row untouched.
        """
        with self._lock, self._connect() as conn:
            draft = self._read(conn, "draft")
            if draft is None:
                raise KeyError("还没有草稿")
            try:
                snapshot = builder(copy.deepcopy(draft))
            except Exception:
                conn.rollback()
                raise
            self._write(conn, "published", snapshot)
            conn.commit()
            return snapshot


def validate_payload(state: dict) -> list[str]:
    from .checks import run_checks

    return run_checks(state)
