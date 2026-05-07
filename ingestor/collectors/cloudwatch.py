"""AWS CloudWatch Logs collector using boto3."""

import asyncio
import json
import logging
from datetime import datetime, timezone, timedelta

from .base import BaseCollector, CollectedItem
from .syslog import _guess_level

logger = logging.getLogger(__name__)

try:
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError
    _BOTO3_AVAILABLE = True
except ImportError:
    _BOTO3_AVAILABLE = False
    # Define dummy exceptions so the rest of the module can reference them
    BotoCoreError = Exception  # type: ignore[misc,assignment]
    ClientError = Exception  # type: ignore[misc,assignment]
    logger.warning("boto3 not installed; CloudWatch collector will be unavailable")


class CloudWatchCollector(BaseCollector):
    """Pull log events from AWS CloudWatch Logs.

    Uses ``nextToken`` for cursor-based pagination so no events are
    re-processed across restarts.  Gracefully handles missing ``boto3``,
    missing IAM permissions, and network errors.
    """

    name: str = "cloudwatch"

    def __init__(
        self,
        log_groups: list[str],
        region: str = "us-west-2",
        lookback_minutes: int = 5,
    ) -> None:
        """Create a CloudWatchCollector.

        Args:
            log_groups:       List of CloudWatch log group names to poll.
            region:           AWS region name.
            lookback_minutes: Minutes to look back on the first run (no cursor).
        """
        self.log_groups = log_groups
        self.region = region
        self.lookback_minutes = lookback_minutes

        # {log_group: next_token_str | None}
        self._tokens: dict[str, str | None] = {lg: None for lg in log_groups}
        self._cursor_str: str = "{}"

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def collect(
        self,
        since: str | None = None,
        cursor: str | None = None,
    ) -> list[CollectedItem]:
        """Pull new log events from all configured log groups.

        Args:
            since:  Unused (nextToken-based).
            cursor: JSON dict mapping log group name → nextToken string.

        Returns:
            List of :class:`CollectedItem` sorted oldest-first.
        """
        if not _BOTO3_AVAILABLE:
            logger.debug("boto3 unavailable; skipping CloudWatch collector")
            return []

        if cursor:
            try:
                self._tokens = json.loads(cursor)
            except (json.JSONDecodeError, TypeError):
                self._tokens = {lg: None for lg in self.log_groups}

        loop = asyncio.get_event_loop()
        all_items: list[CollectedItem] = []

        for log_group in self.log_groups:
            try:
                items = await loop.run_in_executor(
                    None, self._poll_log_group, log_group
                )
                all_items.extend(items)
            except Exception as exc:  # noqa: BLE001
                logger.warning("CloudWatch error for %s: %s", log_group, exc)

        self._cursor_str = json.dumps(self._tokens)
        logger.debug("cloudwatch collected %d items", len(all_items))
        return all_items

    def get_cursor(self) -> str:
        """Return JSON-serialised token dict as cursor."""
        return self._cursor_str

    async def is_available(self) -> bool:
        """Return ``True`` if boto3 is installed and basic STS connectivity works."""
        if not _BOTO3_AVAILABLE:
            return False
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._check_availability)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _poll_log_group(self, log_group: str) -> list[CollectedItem]:
        """Poll one log group synchronously (runs in an executor)."""
        try:
            client = boto3.client("logs", region_name=self.region)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to create boto3 client: %s", exc)
            return []

        token = self._tokens.get(log_group)
        start_time = _ms_since_epoch(
            datetime.now(tz=timezone.utc) - timedelta(minutes=self.lookback_minutes)
        )

        items: list[CollectedItem] = []

        # Paginate through log streams in the group
        try:
            streams_paginator = client.get_paginator("describe_log_streams")
            for page in streams_paginator.paginate(
                logGroupName=log_group,
                orderBy="LastEventTime",
                descending=True,
                PaginationConfig={"MaxItems": 20},
            ):
                for stream in page.get("logStreams", []):
                    stream_name = stream["logStreamName"]
                    stream_items, new_token = self._read_stream(
                        client,
                        log_group,
                        stream_name,
                        token,
                        start_time,
                    )
                    items.extend(stream_items)
                    if new_token:
                        self._tokens[log_group] = new_token
        except (BotoCoreError, ClientError) as exc:
            logger.warning(
                "CloudWatch permission/API error for %s: %s", log_group, exc
            )

        return items

    @staticmethod
    def _read_stream(
        client,
        log_group: str,
        stream_name: str,
        next_token: str | None,
        start_time: int,
    ) -> tuple[list[CollectedItem], str | None]:
        """Read events from a single log stream.  Returns (items, nextToken)."""
        kwargs: dict = {
            "logGroupName": log_group,
            "logStreamName": stream_name,
            "startFromHead": True,
        }
        if next_token:
            kwargs["nextToken"] = next_token
        else:
            kwargs["startTime"] = start_time

        items: list[CollectedItem] = []
        new_token: str | None = None

        try:
            resp = client.get_log_events(**kwargs)
            new_token = resp.get("nextForwardToken")
            for event in resp.get("events", []):
                ts_ms = event.get("timestamp", 0)
                ts = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).isoformat()
                message = event.get("message", "")
                items.append(CollectedItem(
                    source=f"cloudwatch:{log_group}/{stream_name}",
                    content=message,
                    timestamp=ts,
                    level=_guess_level(message),
                    metadata={
                        "log_group": log_group,
                        "stream_name": stream_name,
                        "ingestion_time": event.get("ingestionTime"),
                    },
                ))
        except (BotoCoreError, ClientError) as exc:
            logger.warning("Error reading stream %s/%s: %s", log_group, stream_name, exc)

        return items, new_token

    @staticmethod
    def _check_availability() -> bool:
        """Quick boto3 sanity-check (STS get-caller-identity)."""
        try:
            sts = boto3.client("sts")
            sts.get_caller_identity()
            return True
        except Exception:  # noqa: BLE001
            return False


def _ms_since_epoch(dt: datetime) -> int:
    """Convert a datetime to milliseconds since the Unix epoch."""
    return int(dt.timestamp() * 1000)
