"""Persistent cursor-state storage backed by SQLite."""

import logging
import os
import sqlite3
from pathlib import Path

logger = logging.getLogger(__name__)

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS cursor_state (
    collector  TEXT NOT NULL,
    source     TEXT NOT NULL,
    cursor     TEXT NOT NULL,
    updated_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (collector, source)
);
"""


class CursorState:
    """Persist collector cursor positions in a SQLite database.

    Each cursor is keyed by ``(collector_name, source_identifier)`` so
    different collectors with the same source name don't collide.
    """

    def __init__(self, db_path: str) -> None:
        """Create or open the cursor-state database.

        Args:
            db_path: Path to the SQLite file.  ``~`` is expanded automatically.
                     Parent directories are created if they don't exist.
        """
        resolved = os.path.expanduser(db_path)
        Path(resolved).parent.mkdir(parents=True, exist_ok=True)
        self._db_path = resolved
        self._init_db()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_cursor(self, collector: str, source: str) -> str | None:
        """Return the stored cursor for *(collector, source)*, or ``None``.

        Args:
            collector: Collector name (e.g. ``"journald"``).
            source:    Source identifier (e.g. ``"/var/log/app/app.log"``).
        """
        with self._connect() as conn:
            row = conn.execute(
                "SELECT cursor FROM cursor_state WHERE collector=? AND source=?",
                (collector, source),
            ).fetchone()
            return row[0] if row else None

    def set_cursor(self, collector: str, source: str, cursor: str) -> None:
        """Upsert a cursor for *(collector, source)*.

        Args:
            collector: Collector name.
            source:    Source identifier.
            cursor:    Opaque cursor string to persist.
        """
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO cursor_state (collector, source, cursor, updated_at)
                VALUES (?, ?, ?, datetime('now'))
                ON CONFLICT(collector, source) DO UPDATE
                    SET cursor=excluded.cursor,
                        updated_at=datetime('now')
                """,
                (collector, source, cursor),
            )
            conn.commit()

    def clear_cursor(self, collector: str, source: str) -> None:
        """Delete the cursor for *(collector, source)*.

        Args:
            collector: Collector name.
            source:    Source identifier.
        """
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM cursor_state WHERE collector=? AND source=?",
                (collector, source),
            )
            conn.commit()

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _init_db(self) -> None:
        """Create the cursor_state table if it doesn't exist."""
        with self._connect() as conn:
            conn.execute(_CREATE_TABLE)
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        """Return a new SQLite connection with WAL mode enabled."""
        conn = sqlite3.connect(self._db_path, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn
