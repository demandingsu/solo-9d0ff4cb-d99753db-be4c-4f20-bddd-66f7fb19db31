"""SQLite persistence: draft state + published snapshot live in one row."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path


class Store:
    """One-writer, many-reader JSON document store backed by SQLite."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS workspace ("
                " id INTEGER PRIMARY KEY CHECK (id = 1),"
                " state TEXT NOT NULL,"
                " updated_at TEXT NOT NULL"
                ")"
            )
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def load(self) -> dict | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT state FROM workspace WHERE id = 1").fetchone()
        return json.loads(row["state"]) if row else None

    def save(self, state: dict) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO workspace (id, state, updated_at) "
                "VALUES (1, ?, datetime('now')) "
                "ON CONFLICT(id) DO UPDATE SET state = excluded.state, "
                "updated_at = excluded.updated_at",
                (json.dumps(state, ensure_ascii=False),),
            )
            conn.commit()


def validate_payload(state: dict) -> list[str]:
    from .checks import run_checks

    return run_checks(state)
