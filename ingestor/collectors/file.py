"""Generic file/glob collector with byte-offset cursor and rotation detection."""

import asyncio
import glob
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from .base import BaseCollector, CollectedItem
from .syslog import _guess_level  # reuse keyword-based level guesser

logger = logging.getLogger(__name__)


class FileCollector(BaseCollector):
    """Read log files matching one or more glob patterns.

    Tracks the byte offset per file so it can resume after a restart without
    re-processing old lines.  Detects log rotation by comparing the current
    inode against the stored inode — if they differ the offset resets to 0.
    """

    name: str = "file"

    def __init__(
        self,
        globs: list[str],
        max_bytes_per_file: int = 256 * 1024,
    ) -> None:
        """Create a FileCollector.

        Args:
            globs:             List of glob patterns, e.g. ``["/var/log/app/*.log"]``.
            max_bytes_per_file: Maximum bytes to read per file per cycle (default 256 KiB).
        """
        self.globs = globs
        self.max_bytes_per_file = max_bytes_per_file

        # {path_str: {"offset": int, "inode": int}}
        self._file_state: dict[str, dict] = {}
        # Cursor is the JSON-serialised _file_state
        self._cursor_str: str = "{}"

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def collect(
        self,
        since: str | None = None,
        cursor: str | None = None,
    ) -> list[CollectedItem]:
        """Read new lines from all files matching the configured globs.

        Args:
            since:  Unused (offset-based).
            cursor: JSON-serialised file-state dict from a previous run.

        Returns:
            List of :class:`CollectedItem` sorted oldest-first.
        """
        if cursor:
            self._restore_cursor(cursor)

        matched_paths = self._expand_globs()
        if not matched_paths:
            logger.debug("file collector: no files matched globs %s", self.globs)
            return []

        loop = asyncio.get_event_loop()
        all_items: list[CollectedItem] = []

        for path_str in matched_paths:
            try:
                stat = os.stat(path_str)
            except OSError as exc:
                logger.warning("Cannot stat %s: %s", path_str, exc)
                continue

            current_inode = stat.st_ino
            state = self._file_state.get(path_str, {"offset": 0, "inode": current_inode})

            # Detect rotation
            if state["inode"] != current_inode:
                logger.info("Rotation detected for %s; resetting offset", path_str)
                state = {"offset": 0, "inode": current_inode}

            items = await loop.run_in_executor(
                None, self._read_file, path_str, state["offset"]
            )
            self._file_state[path_str] = {
                "offset": state["offset"] + sum(
                    len(line.encode()) + 1 for line in items
                ) if items else state["offset"],
                "inode": current_inode,
            }
            # Re-read actual offset from file after reading
            self._file_state[path_str]["offset"] = self._last_offset
            all_items.extend(items)

        self._cursor_str = json.dumps(self._file_state)
        logger.debug("file collector: collected %d items", len(all_items))
        return all_items

    def get_cursor(self) -> str:
        """Return JSON-serialised file state as cursor."""
        return self._cursor_str

    async def is_available(self) -> bool:
        """Return ``True`` if at least one file matching the globs exists."""
        return bool(self._expand_globs())

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    _last_offset: int = 0  # updated by _read_file

    def _expand_globs(self) -> list[str]:
        """Expand all glob patterns and return a sorted list of existing paths."""
        paths: list[str] = []
        for pattern in self.globs:
            paths.extend(glob.glob(pattern, recursive=True))
        return sorted(set(paths))

    def _restore_cursor(self, cursor: str) -> None:
        """Parse a JSON cursor string back into _file_state."""
        try:
            self._file_state = json.loads(cursor)
        except (json.JSONDecodeError, TypeError):
            self._file_state = {}

    def _read_file(self, path_str: str, offset: int) -> list[CollectedItem]:
        """Read up to ``max_bytes_per_file`` from *path_str* starting at *offset*.

        Updates ``_last_offset`` with the new position.
        """
        items: list[CollectedItem] = []
        try:
            with open(path_str, "rb") as fh:
                fh.seek(offset)
                raw = fh.read(self.max_bytes_per_file)
                self._last_offset = fh.tell()
        except OSError as exc:
            logger.warning("Cannot read %s: %s", path_str, exc)
            self._last_offset = offset
            return []

        now = datetime.now(tz=timezone.utc).isoformat()
        for line in raw.decode(errors="replace").splitlines():
            line = line.rstrip()
            if not line:
                continue
            items.append(
                CollectedItem(
                    source=path_str,
                    content=line,
                    timestamp=now,
                    level=_guess_level(line),
                    metadata={"file": path_str},
                )
            )
        return items
