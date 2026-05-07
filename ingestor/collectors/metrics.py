"""System metrics collector using psutil."""

import asyncio
import logging
import os
from datetime import datetime, timezone

from .base import BaseCollector, CollectedItem

logger = logging.getLogger(__name__)

try:
    import psutil
    _PSUTIL_AVAILABLE = True
except ImportError:
    _PSUTIL_AVAILABLE = False
    logger.warning("psutil not installed; metrics collector will be unavailable")


class MetricsCollector(BaseCollector):
    """Collect basic system metrics via ``psutil``.

    Items are only produced when a threshold is breached, so a healthy
    system returns an empty list.

    Thresholds:

    * CPU usage > ``cpu_threshold`` % (measured over a 1-second interval) → **error**
    * Memory usage > ``mem_threshold`` % → **warn**
    * Disk usage > ``disk_threshold`` % on any monitored mount → **error**
    * 1-minute load average > ``2 × cpu_count`` → **warn**
    """

    name: str = "metrics"

    def __init__(
        self,
        cpu_threshold: float = 90.0,
        mem_threshold: float = 85.0,
        disk_threshold: float = 90.0,
        mount_points: list[str] | None = None,
    ) -> None:
        """Create a MetricsCollector.

        Args:
            cpu_threshold:  CPU percent above which an error item is emitted.
            mem_threshold:  Memory percent above which a warn item is emitted.
            disk_threshold: Disk percent above which an error item is emitted.
            mount_points:   Mount points to check.  Defaults to ``["/"]``.
        """
        self.cpu_threshold = cpu_threshold
        self.mem_threshold = mem_threshold
        self.disk_threshold = disk_threshold
        self.mount_points = mount_points or ["/"]
        self._cursor_str: str = ""

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def collect(
        self,
        since: str | None = None,
        cursor: str | None = None,
    ) -> list[CollectedItem]:
        """Sample system metrics and return items for any threshold breaches.

        Args:
            since:  Unused.
            cursor: Unused.

        Returns:
            List of :class:`CollectedItem` (empty when all metrics are healthy).
        """
        if not _PSUTIL_AVAILABLE:
            return []

        loop = asyncio.get_event_loop()
        items = await loop.run_in_executor(None, self._sample_metrics)
        now = datetime.now(tz=timezone.utc).isoformat()
        self._cursor_str = now
        return items

    def get_cursor(self) -> str:
        """Return the ISO timestamp of the last sample."""
        return self._cursor_str

    async def is_available(self) -> bool:
        """Return ``True`` if psutil is installed."""
        return _PSUTIL_AVAILABLE

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _sample_metrics(self) -> list[CollectedItem]:
        """Blocking metric sample — run in an executor thread."""
        now = datetime.now(tz=timezone.utc).isoformat()
        hostname = _hostname()
        items: list[CollectedItem] = []

        # CPU
        try:
            cpu_pct = psutil.cpu_percent(interval=1)
            if cpu_pct > self.cpu_threshold:
                items.append(CollectedItem(
                    source="metrics",
                    content=f"CPU usage critical: {cpu_pct:.1f}% (threshold {self.cpu_threshold}%)",
                    timestamp=now,
                    level="error",
                    metadata={"metric": "cpu_percent", "value": cpu_pct, "hostname": hostname},
                ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("CPU metric error: %s", exc)

        # Memory
        try:
            mem = psutil.virtual_memory()
            mem_pct = mem.percent
            if mem_pct > self.mem_threshold:
                items.append(CollectedItem(
                    source="metrics",
                    content=(
                        f"Memory usage high: {mem_pct:.1f}% used "
                        f"({mem.used // 1024 // 1024} MiB / {mem.total // 1024 // 1024} MiB)"
                    ),
                    timestamp=now,
                    level="warn",
                    metadata={"metric": "memory_percent", "value": mem_pct, "hostname": hostname},
                ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Memory metric error: %s", exc)

        # Disk
        for mount in self.mount_points:
            try:
                disk = psutil.disk_usage(mount)
                disk_pct = disk.percent
                if disk_pct > self.disk_threshold:
                    items.append(CollectedItem(
                        source="metrics",
                        content=(
                            f"Disk usage critical on {mount}: {disk_pct:.1f}% "
                            f"({disk.used // 1024 // 1024 // 1024} GiB / "
                            f"{disk.total // 1024 // 1024 // 1024} GiB)"
                        ),
                        timestamp=now,
                        level="error",
                        metadata={
                            "metric": "disk_percent",
                            "mount": mount,
                            "value": disk_pct,
                            "hostname": hostname,
                        },
                    ))
            except Exception as exc:  # noqa: BLE001
                logger.warning("Disk metric error for %s: %s", mount, exc)

        # Load average
        try:
            cpu_count = psutil.cpu_count(logical=True) or 1
            load1, _, _ = os.getloadavg()
            if load1 > 2 * cpu_count:
                items.append(CollectedItem(
                    source="metrics",
                    content=(
                        f"Load average high: {load1:.2f} "
                        f"(threshold {2 * cpu_count} = 2 × {cpu_count} CPUs)"
                    ),
                    timestamp=now,
                    level="warn",
                    metadata={
                        "metric": "load_avg_1m",
                        "value": load1,
                        "cpu_count": cpu_count,
                        "hostname": hostname,
                    },
                ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Load average error: %s", exc)

        logger.debug("metrics: %d threshold breaches", len(items))
        return items


def _hostname() -> str:
    """Return the current hostname."""
    import socket
    try:
        return socket.gethostname()
    except Exception:  # noqa: BLE001
        return "unknown"
