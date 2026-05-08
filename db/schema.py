"""SQLite schema creation and database management."""

import logging
import os
import sqlite3
from pathlib import Path

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ingest_runs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id            TEXT    NOT NULL,
    items_collected     INTEGER DEFAULT 0,
    chunks_created      INTEGER DEFAULT 0,
    chunks_dispatched   INTEGER DEFAULT 0,
    errors              INTEGER DEFAULT 0,
    duration_ms         INTEGER,
    created_at          TEXT    DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS dispatched_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          INTEGER REFERENCES ingest_runs(id),
    capability      TEXT    NOT NULL,
    mcp_instance_id TEXT,
    classification  TEXT,
    score           REAL,
    summary         TEXT,
    success         INTEGER DEFAULT 1,
    error           TEXT,
    duration_ms     INTEGER,
    created_at      TEXT    DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS cursor_state (
    collector   TEXT NOT NULL,
    source      TEXT NOT NULL,
    cursor      TEXT NOT NULL,
    updated_at  TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (collector, source)
);

CREATE TABLE IF NOT EXISTS playbook_executions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    playbook_id     TEXT    NOT NULL,
    tool            TEXT    NOT NULL,
    capability      TEXT    NOT NULL,
    exit_code       INTEGER,
    stdout          TEXT,
    stderr          TEXT,
    duration_ms     INTEGER,
    dry_run         INTEGER DEFAULT 0,
    executed        INTEGER DEFAULT 0,
    skipped_reason  TEXT,
    created_at      TEXT    DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_exec_tool    ON playbook_executions(tool);
CREATE INDEX IF NOT EXISTS idx_exec_created ON playbook_executions(created_at);
"""


def init_db(db_path: str) -> sqlite3.Connection:
    """Initialise the database, creating all tables if they don't exist.

    Args:
        db_path: Path to the SQLite file.  ``~`` is expanded automatically.
                 Parent directories are created if they don't exist.

    Returns:
        An open :class:`sqlite3.Connection` with WAL mode enabled.
    """
    resolved = os.path.expanduser(db_path)
    Path(resolved).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(resolved, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(_SCHEMA)
    conn.commit()
    logger.debug("Database initialised at %s", resolved)
    return conn


class Database:
    """Thin wrapper around :func:`sqlite3.connect` with run-tracking helpers."""

    def __init__(self, db_path: str) -> None:
        """Open (or create) the database.

        Args:
            db_path: Path to the SQLite file.
        """
        self._db_path = os.path.expanduser(db_path)
        self._conn = init_db(db_path)

    # ------------------------------------------------------------------
    # Run tracking
    # ------------------------------------------------------------------

    def start_run(self, agent_id: str) -> int:
        """Insert a new ingest_run row and return its ``id``.

        Args:
            agent_id: Identifier of the calling agent instance.
        """
        cur = self._conn.execute(
            "INSERT INTO ingest_runs (agent_id) VALUES (?)", (agent_id,)
        )
        self._conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    def finish_run(
        self,
        run_id: int,
        items_collected: int,
        chunks_created: int,
        chunks_dispatched: int,
        errors: int,
        duration_ms: int,
    ) -> None:
        """Update an ingest_run row with final statistics.

        Args:
            run_id:             Row ID from :meth:`start_run`.
            items_collected:    Total raw items collected this run.
            chunks_created:     Number of chunks built from those items.
            chunks_dispatched:  Chunks successfully dispatched.
            errors:             Number of dispatch errors.
            duration_ms:        Total run duration in milliseconds.
        """
        self._conn.execute(
            """
            UPDATE ingest_runs
            SET items_collected=?, chunks_created=?, chunks_dispatched=?,
                errors=?, duration_ms=?
            WHERE id=?
            """,
            (items_collected, chunks_created, chunks_dispatched, errors, duration_ms, run_id),
        )
        self._conn.commit()

    def log_dispatch(
        self,
        run_id: int,
        capability: str,
        mcp_instance_id: str,
        classification: str,
        score: float,
        summary: str,
        success: bool,
        error: str | None,
        duration_ms: int,
    ) -> None:
        """Insert a dispatched_items row.

        Args:
            run_id:          Parent run ID.
            capability:      MCP capability name routed to.
            mcp_instance_id: MCP server instance ID from the registry.
            classification:  Chunk classification (e.g. ``"logs.error"``).
            score:           Chunk relevance score (0.0–1.0).
            summary:         Short text summary of the chunk.
            success:         Whether the dispatch succeeded.
            error:           Error message if *success* is ``False``.
            duration_ms:     HTTP round-trip time in milliseconds.
        """
        self._conn.execute(
            """
            INSERT INTO dispatched_items
                (run_id, capability, mcp_instance_id, classification, score,
                 summary, success, error, duration_ms)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id, capability, mcp_instance_id, classification, score,
                summary, 1 if success else 0, error, duration_ms,
            ),
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Status queries
    # ------------------------------------------------------------------

    def get_last_run(self, agent_id: str) -> dict | None:
        """Return statistics for the most recent run, or ``None``."""
        row = self._conn.execute(
            """
            SELECT created_at, items_collected, chunks_created,
                   chunks_dispatched, errors, duration_ms
            FROM ingest_runs
            WHERE agent_id=?
            ORDER BY id DESC LIMIT 1
            """,
            (agent_id,),
        ).fetchone()
        if not row:
            return None
        return {
            "at": row[0],
            "items_collected": row[1],
            "chunks_created": row[2],
            "chunks_dispatched": row[3],
            "errors": row[4],
            "duration_ms": row[5],
        }

    def get_totals(self, agent_id: str) -> dict:
        """Return cumulative statistics across all runs."""
        row = self._conn.execute(
            """
            SELECT COUNT(*), SUM(items_collected), SUM(chunks_dispatched), SUM(errors)
            FROM ingest_runs
            WHERE agent_id=?
            """,
            (agent_id,),
        ).fetchone()
        return {
            "runs": row[0] or 0,
            "items_collected": row[1] or 0,
            "chunks_dispatched": row[2] or 0,
            "errors": row[3] or 0,
        }

    def get_dispatch_by_capability(self) -> dict[str, int]:
        """Return total dispatches grouped by capability."""
        rows = self._conn.execute(
            "SELECT capability, COUNT(*) FROM dispatched_items WHERE success=1 GROUP BY capability"
        ).fetchall()
        return {row[0]: row[1] for row in rows}
