"""Base collector abstract class and shared data model."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class CollectedItem:
    """A single collected log entry, metric alert, or event."""

    source: str      # e.g. "journald", "/var/log/app/app.log"
    content: str     # raw text content
    timestamp: str   # ISO 8601
    level: str       # "error", "warn", "info", "debug"
    metadata: dict = field(default_factory=dict)  # source-specific extras


class BaseCollector(ABC):
    """Abstract base for all data collectors.

    Subclasses must override ``name``, ``collect()``, and ``get_cursor()``.
    The ``is_available()`` method should return ``False`` when the underlying
    data source cannot be reached so the agent can skip it gracefully.
    """

    name: str = "base"  # override in every subclass

    @abstractmethod
    async def collect(
        self,
        since: str | None = None,
        cursor: str | None = None,
    ) -> list[CollectedItem]:
        """Collect new items since the given cursor / timestamp.

        Args:
            since:  ISO 8601 timestamp — used when no opaque cursor is available.
            cursor: Opaque string representing the last-seen position
                    (journald cursor, byte offset, CloudWatch nextToken, …).

        Returns:
            List of :class:`CollectedItem` sorted oldest-first.
        """
        ...

    @abstractmethod
    def get_cursor(self) -> str:
        """Return the current cursor position for persistence in :class:`CursorState`."""
        ...

    async def is_available(self) -> bool:
        """Return ``True`` if this collector's data source is accessible."""
        return True
