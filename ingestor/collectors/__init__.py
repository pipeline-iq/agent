"""Collectors package — one module per data source."""

from .base import BaseCollector, CollectedItem
from .journald import JournaldCollector
from .syslog import SyslogCollector
from .file import FileCollector
from .metrics import MetricsCollector
from .cloudwatch import CloudWatchCollector

__all__ = [
    "BaseCollector",
    "CollectedItem",
    "JournaldCollector",
    "SyslogCollector",
    "FileCollector",
    "MetricsCollector",
    "CloudWatchCollector",
]
