"""Syslog collector — tails /var/log/syslog or /var/log/messages."""

import asyncio
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from .base import BaseCollector, CollectedItem

logger = logging.getLogger(__name__)

# Standard syslog line pattern: "May  7 19:00:01 hostname process[pid]: message"
_SYSLOG_RE = re.compile(
    r"^(?P<month>\w{3})\s+(?P<day>\d+)\s+(?P<time>\d{2}:\d{2}:\d{2})"
    r"\s+(?P<host>\S+)\s+(?P<proc>[^\[:\s]+)(?:\[(?P<pid>\d+)\])?:\s*(?P<msg>.*)$"
)

_LEVEL_KEYWORDS: dict[str, str] = {
    "error": "error",
    "err": "error",
    "crit": "error",
    "alert": "error",
    "emerg": "error",
    "fail": "error",
    "panic": "error",
    "warn": "warn",
    "warning": "warn",
}


def _detect_syslog_path() -> Path | None:
    """Detect the system syslog file (Debian or RHEL/Amazon Linux)."""
    for candidate in ("/var/log/syslog", "/var/log/messages"):
        p = Path(candidate)
        if p.exists():
            return p
    return None


def _guess_level(message: str) -> str:
    """Guess log level from message text keywords."""
    lower = message.lower()
    for keyword, level in _LEVEL_KEYWORDS.items():
        if keyword in lower:
            return level
    return "info"


class SyslogCollector(BaseCollector):
    """Tail ``/var/log/syslog`` (Debian) or ``/var/log/messages`` (RHEL/Amazon).

    Uses the file byte offset as the cursor so it can resume exactly where
    it left off after an agent restart.  Handles log rotation by checking
    the current inode against the stored inode — if they differ the offset
    resets to ``0``.
    """

    name: str = "syslog"

    def __init__(
        self,
        path: str | None = None,
        max_bytes: int = 512 * 1024,
    ) -> None:
        """Create a SyslogCollector.

        Args:
            path:      Explicit path to the syslog file.  Auto-detected when
                       ``None``.
            max_bytes: Maximum bytes to read per cycle (default: 512 KiB).
        """
        self._path: Path | None = Path(path) if path else None
        self.max_bytes = max_bytes
        self._offset: int = 0
        self._inode: int | None = None
        self._cursor_str: str = ""

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def collect(
        self,
        since: str | None = None,
        cursor: str | None = None,
    ) -> list[CollectedItem]:
        """Read new syslog lines since the last byte-offset cursor.

        Args:
            since:  Unused (offset-based; provided for interface compat).
            cursor: Serialised cursor in the form ``"<offset>:<inode>"``.

        Returns:
            List of :class:`CollectedItem` sorted oldest-first.
        """
        path = self._resolve_path()
        if path is None:
            logger.warning("No syslog file found; skipping syslog collector")
            return []

        # Restore cursor
        if cursor:
            self._restore_cursor(cursor)

        try:
            stat = os.stat(path)
        except OSError as exc:
            logger.warning("Cannot stat %s: %s", path, exc)
            return []

        current_inode = stat.st_ino

        # Detect log rotation
        if self._inode is not None and current_inode != self._inode:
            logger.info("Syslog rotation detected (inode change); resetting offset")
            self._offset = 0

        self._inode = current_inode

        loop = asyncio.get_event_loop()
        raw = await loop.run_in_executor(None, self._read_chunk, path)
        if not raw:
            return []

        items: list[CollectedItem] = []
        for line in raw.decode(errors="replace").splitlines():
            line = line.rstrip()
            if not line:
                continue
            item = self._parse_line(line, str(path))
            items.append(item)

        self._cursor_str = f"{self._offset}:{self._inode}"
        logger.debug("syslog collected %d items from %s", len(items), path)
        return items

    def get_cursor(self) -> str:
        """Return current cursor string ``"<offset>:<inode>"``."""
        return self._cursor_str

    async def is_available(self) -> bool:
        """Return ``True`` if a syslog file can be found and read."""
        path = self._resolve_path()
        return path is not None and os.access(path, os.R_OK)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _resolve_path(self) -> Path | None:
        if self._path is not None:
            return self._path if self._path.exists() else None
        return _detect_syslog_path()

    def _restore_cursor(self, cursor: str) -> None:
        """Parse and apply a stored cursor string."""
        parts = cursor.split(":", 1)
        try:
            self._offset = int(parts[0])
            self._inode = int(parts[1]) if len(parts) > 1 else None
        except ValueError:
            self._offset = 0
            self._inode = None

    def _read_chunk(self, path: Path) -> bytes:
        """Read up to ``max_bytes`` starting from ``_offset`` (blocking I/O)."""
        try:
            with open(path, "rb") as fh:
                fh.seek(self._offset)
                chunk = fh.read(self.max_bytes)
                self._offset = fh.tell()
            return chunk
        except OSError as exc:
            logger.warning("Error reading %s: %s", path, exc)
            return b""

    @staticmethod
    def _parse_line(line: str, source: str) -> CollectedItem:
        """Parse a syslog-format line into a :class:`CollectedItem`."""
        m = _SYSLOG_RE.match(line)
        now = datetime.now(tz=timezone.utc)

        if m:
            month = m.group("month")
            day = m.group("day").zfill(2)
            time_str = m.group("time")
            year = now.year
            try:
                ts = datetime.strptime(
                    f"{year} {month} {day} {time_str}", "%Y %b %d %H:%M:%S"
                ).replace(tzinfo=timezone.utc).isoformat()
            except ValueError:
                ts = now.isoformat()
            message = m.group("msg")
            host = m.group("host")
            proc = m.group("proc")
            pid = m.group("pid") or ""
        else:
            ts = now.isoformat()
            message = line
            host = ""
            proc = ""
            pid = ""

        level = _guess_level(message)

        return CollectedItem(
            source=source,
            content=line,
            timestamp=ts,
            level=level,
            metadata={
                "host": host,
                "process": proc,
                "pid": pid,
            },
        )
