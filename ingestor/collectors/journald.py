"""Journald collector — reads systemd journal via journalctl."""

import asyncio
import json
import logging
import shutil
from datetime import datetime, timezone

from .base import BaseCollector, CollectedItem

logger = logging.getLogger(__name__)

# Journald PRIORITY field → ingestor level
_PRIORITY_MAP: dict[int, str] = {
    0: "error",  # emerg
    1: "error",  # alert
    2: "error",  # crit
    3: "error",  # err
    4: "warn",   # warning
    5: "info",   # notice
    6: "info",   # info
    7: "info",   # debug
}


class JournaldCollector(BaseCollector):
    """Collect log entries from the systemd journal using ``journalctl``.

    Uses cursor-based resumption (``--after-cursor``) so no entries are
    processed twice across restarts.  Falls back to ``--since`` when no
    cursor is available.

    Priority mapping (journald PRIORITY field)::

        0-3 → error
        4   → warn
        5-7 → info
    """

    name: str = "journald"

    def __init__(
        self,
        units: list[str] | None = None,
        min_priority: int = 5,
        max_lines: int = 1000,
    ) -> None:
        """Create a JournaldCollector.

        Args:
            units:        Optional list of systemd unit names to filter by.
            min_priority: Minimum journald priority level to include
                          (0 = emerg … 7 = debug).  Default 5 = notice and above.
            max_lines:    Maximum number of journal entries to read per cycle.
        """
        self.units = units or []
        self.min_priority = min_priority
        self.max_lines = max_lines
        self._cursor: str | None = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def collect(
        self,
        since: str | None = None,
        cursor: str | None = None,
    ) -> list[CollectedItem]:
        """Read new journal entries since the last cursor / timestamp.

        Args:
            since:  ISO 8601 timestamp fallback when *cursor* is ``None``.
            cursor: Journald cursor string from a previous run.

        Returns:
            List of :class:`CollectedItem` sorted oldest-first.
        """
        if not await self.is_available():
            logger.warning("journalctl not available; skipping journald collector")
            return []

        cmd = self._build_command(cursor=cursor, since=since)
        logger.debug("journald cmd: %s", " ".join(cmd))

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await proc.communicate()
        except Exception as exc:  # noqa: BLE001
            logger.error("journalctl subprocess error: %s", exc)
            return []

        if proc.returncode not in (0, 1):  # 1 = no entries (ok)
            logger.error(
                "journalctl exited %d: %s",
                proc.returncode,
                stderr.decode(errors="replace")[:500],
            )
            return []

        items: list[CollectedItem] = []
        for line in stdout.decode(errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            item = self._parse_line(line)
            if item is not None:
                items.append(item)

        # Cap to max_lines (journalctl may not honor --lines perfectly with cursors)
        items = items[-self.max_lines :]

        # Update internal cursor to the last entry's __CURSOR field
        if items:
            last_cursor = items[-1].metadata.get("__CURSOR")
            if last_cursor:
                self._cursor = last_cursor

        logger.debug("journald collected %d items", len(items))
        return items

    def get_cursor(self) -> str:
        """Return the current journald cursor string."""
        return self._cursor or ""

    async def is_available(self) -> bool:
        """Return ``True`` if ``journalctl`` is present on ``PATH``."""
        return shutil.which("journalctl") is not None

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _build_command(
        self,
        cursor: str | None,
        since: str | None,
    ) -> list[str]:
        """Build the ``journalctl`` command list."""
        cmd = [
            "journalctl",
            "--output=json",
            "--no-pager",
            f"--priority=0..{self.min_priority}",
            f"--lines={self.max_lines}",
        ]
        if cursor:
            cmd.append(f"--after-cursor={cursor}")
        elif since:
            cmd.append(f'--since={since}')
        else:
            # Default: last 5 minutes on first run
            cmd.append("--since=-5m")

        for unit in self.units:
            cmd.extend(["-u", unit])

        return cmd

    def _parse_line(self, line: str) -> CollectedItem | None:
        """Parse a single JSON line from journalctl output."""
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            return None

        priority = int(entry.get("PRIORITY", 6))
        level = _PRIORITY_MAP.get(priority, "info")

        # ISO 8601 timestamp from __REALTIME_TIMESTAMP (microseconds since epoch)
        ts_us = entry.get("__REALTIME_TIMESTAMP")
        if ts_us:
            try:
                ts = datetime.fromtimestamp(int(ts_us) / 1_000_000, tz=timezone.utc).isoformat()
            except (ValueError, OverflowError):
                ts = datetime.now(tz=timezone.utc).isoformat()
        else:
            ts = datetime.now(tz=timezone.utc).isoformat()

        message = (
            entry.get("MESSAGE")
            or entry.get("MESSAGE_ID", "")
        )
        if isinstance(message, list):
            message = " ".join(str(b) for b in message)
        message = str(message)

        unit = entry.get("_SYSTEMD_UNIT", entry.get("SYSLOG_IDENTIFIER", "unknown"))

        content = f"[{ts}] {unit}: {message}"

        return CollectedItem(
            source="journald",
            content=content,
            timestamp=ts,
            level=level,
            metadata={
                "__CURSOR": entry.get("__CURSOR", ""),
                "_SYSTEMD_UNIT": unit,
                "PRIORITY": priority,
                "_HOSTNAME": entry.get("_HOSTNAME", ""),
            },
        )
