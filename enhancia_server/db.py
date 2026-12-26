"""SQLite connection and tiny migration runner."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence

MIGRATIONS: list[list[str]] = [
    [
        """
        CREATE TABLE pipelines (
            id TEXT PRIMARY KEY,
            slug TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            stages TEXT NOT NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """,
        """
        CREATE TABLE items (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            session_id TEXT,
            label TEXT NOT NULL,
            source_relpath TEXT NOT NULL,
            source_url TEXT,
            queue TEXT,
            position INTEGER NOT NULL DEFAULT 0,
            pipeline_slug TEXT NOT NULL,
            pipeline_snapshot TEXT NOT NULL,
            output_relpath TEXT NOT NULL,
            status TEXT NOT NULL,
            stage_index INTEGER NOT NULL DEFAULT 0,
            stages_state TEXT NOT NULL,
            ready_at REAL,
            error TEXT,
            download_state TEXT NOT NULL DEFAULT 'none',
            download_progress REAL NOT NULL DEFAULT 0,
            download_error TEXT,
            created_at REAL NOT NULL,
            started_at REAL,
            finished_at REAL,
            updated_at REAL NOT NULL
        )
        """,
        "CREATE INDEX idx_items_kind_status ON items(kind, status)",
        "CREATE INDEX idx_items_queue ON items(queue, position)",
        "CREATE INDEX idx_items_session ON items(session_id)",
        """
        CREATE TABLE preview_sessions (
            id TEXT PRIMARY KEY,
            source_relpath TEXT NOT NULL,
            timestamp REAL NOT NULL,
            duration REAL NOT NULL,
            clip_relpath TEXT NOT NULL,
            clip_status TEXT NOT NULL,
            clip_error TEXT,
            created_at REAL NOT NULL
        )
        """,
        """
        CREATE TABLE preview_candidates (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES preview_sessions(id) ON DELETE CASCADE,
            label TEXT NOT NULL,
            slug TEXT NOT NULL,
            item_id TEXT NOT NULL,
            UNIQUE(session_id, slug)
        )
        """,
        "CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    ],
    [
        "ALTER TABLE preview_sessions ADD COLUMN source_url TEXT",
        "ALTER TABLE preview_sessions ADD COLUMN download_progress REAL NOT NULL DEFAULT 0",
    ],
]


class Database:
    """One SQLite file in WAL mode, used by the single server process."""

    def __init__(self, path: Path):
        self.path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=5000")

    def migrate(self) -> None:
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        for number, statements in enumerate(MIGRATIONS[version:], start=version + 1):
            with self.transaction():
                for sql in statements:
                    self.conn.execute(sql)
                self.conn.execute(f"PRAGMA user_version = {number}")

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        return self.conn.execute(sql, params)

    def fetchone(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        return list(self.conn.execute(sql, params).fetchall())

    def close(self) -> None:
        self.conn.close()
