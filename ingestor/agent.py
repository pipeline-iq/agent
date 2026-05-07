"""IngestorAgent — main orchestrator for the ingestor-agent service."""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
from dataclasses import dataclass, field
from typing import Any

from ingestor.collectors.base import BaseCollector, CollectedItem
from ingestor.collectors.cloudwatch import CloudWatchCollector
from ingestor.collectors.file import FileCollector
from ingestor.collectors.journald import JournaldCollector
from ingestor.collectors.metrics import MetricsCollector
from ingestor.collectors.syslog import SyslogCollector
from ingestor.dispatcher import Dispatcher, DispatchResult
from ingestor.pipeline.chunker import chunk_items
from ingestor.pipeline.summarizer import Summarizer
from ingestor.registry_client import RegistryClient
from ingestor.state import CursorState
from db.schema import Database

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Configuration model
# ---------------------------------------------------------------------------

@dataclass
class AgentConfig:
    """Full configuration for :class:`IngestorAgent`.

    All fields can be populated from environment variables by calling
    :func:`AgentConfig.from_env`.
    """

    # Identity
    agent_id: str = "ingestor-1"
    node_hostname: str = field(default_factory=socket.gethostname)

    # Pipeline-IQ registry
    registry_url: str = "http://localhost:8200"
    registry_api_key: str = ""

    # Run interval
    run_interval_seconds: int = 60

    # Collectors to enable (comma-separated in env)
    enabled_collectors: list[str] = field(
        default_factory=lambda: ["journald", "file", "metrics"]
    )

    # Summarization
    summarize_enabled: bool = True
    summarizer_backend: str = "ollama"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "llama3:8b"
    anthropic_api_key: str = ""

    # Chunking
    chunk_size_tokens: int = 4000
    max_chunks_per_cycle: int = 50

    # Routing
    routing: dict[str, str] = field(default_factory=lambda: {
        "logs.error": "ansible.playbook.generate",
        "logs.warn": "log.analysis.summarize",
        "metrics.alert": "ansible.playbook.generate",
        "logs.info": "log.analysis.summarize",
    })

    # File collector globs (semicolon-separated in env)
    file_globs: list[str] = field(
        default_factory=lambda: ["/var/log/app/*.log", "/var/log/nginx/*.log"]
    )

    # CloudWatch
    cloudwatch_enabled: bool = False
    cloudwatch_log_groups: list[str] = field(default_factory=list)
    aws_region: str = "us-west-2"

    # HTTP API
    http_port: int = 8300

    # Database
    db_path: str = "~/.openclaw/data/ingestor.db"

    # Logging
    log_level: str = "info"

    @classmethod
    def from_env(cls) -> "AgentConfig":
        """Build an :class:`AgentConfig` from environment variables.

        Environment variable names match the ``.env.example`` / Ansible template.
        """
        def _list(key: str, default: str = "", sep: str = ",") -> list[str]:
            raw = os.environ.get(key, default).strip()
            return [s.strip() for s in raw.split(sep) if s.strip()] if raw else []

        def _bool(key: str, default: bool = False) -> bool:
            return os.environ.get(key, str(default)).lower() in ("1", "true", "yes")

        def _int(key: str, default: int) -> int:
            try:
                return int(os.environ.get(key, str(default)))
            except ValueError:
                return default

        return cls(
            agent_id=os.environ.get("AGENT_ID", "ingestor-1"),
            node_hostname=socket.gethostname(),
            registry_url=os.environ.get("REGISTRY_URL", "http://localhost:8200"),
            registry_api_key=os.environ.get("REGISTRY_API_KEY", ""),
            run_interval_seconds=_int("RUN_INTERVAL_SECONDS", 60),
            enabled_collectors=_list("ENABLED_COLLECTORS", "journald,file,metrics"),
            summarize_enabled=_bool("SUMMARIZE_ENABLED", True),
            summarizer_backend=os.environ.get("SUMMARIZER_BACKEND", "ollama"),
            ollama_url=os.environ.get("OLLAMA_URL", "http://localhost:11434"),
            ollama_model=os.environ.get("OLLAMA_MODEL", "llama3:8b"),
            anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY", ""),
            chunk_size_tokens=_int("CHUNK_SIZE_TOKENS", 4000),
            max_chunks_per_cycle=_int("MAX_CHUNKS_PER_CYCLE", 50),
            file_globs=_list("FILE_GLOBS", "/var/log/app/*.log", sep=";"),
            cloudwatch_enabled=_bool("CLOUDWATCH_ENABLED", False),
            cloudwatch_log_groups=_list("CLOUDWATCH_LOG_GROUPS", ""),
            aws_region=os.environ.get("AWS_REGION", "us-west-2"),
            http_port=_int("HTTP_PORT", 8300),
            db_path=os.environ.get("DB_PATH", "~/.openclaw/data/ingestor.db"),
            log_level=os.environ.get("LOG_LEVEL", "info"),
        )


# ---------------------------------------------------------------------------
# Run result
# ---------------------------------------------------------------------------

@dataclass
class RunResult:
    """Statistics from one full collect→process→dispatch cycle."""

    items_collected: int = 0
    chunks_created: int = 0
    chunks_dispatched: int = 0
    errors: int = 0
    duration_ms: int = 0
    run_id: int = 0


# ---------------------------------------------------------------------------
# Main agent
# ---------------------------------------------------------------------------

class IngestorAgent:
    """Orchestrate the full ingest pipeline on a configurable interval.

    On each cycle:

    1. Call each enabled collector to fetch new raw data since its last cursor.
    2. Pass raw data through ``chunker → scorer → summarizer`` pipeline.
    3. Dispatch summarized chunks to the appropriate MCP via registry routing.
    4. Persist updated cursor state in SQLite.
    5. Record run statistics.

    The agent loop runs as an ``asyncio`` task alongside the FastAPI server.
    """

    def __init__(self, config: AgentConfig) -> None:
        """Create an IngestorAgent.

        Args:
            config: Fully populated :class:`AgentConfig`.
        """
        self.config = config
        self._start_time: float = time.monotonic()
        self._last_run_result: RunResult | None = None
        self._last_run_at: str = ""
        self._running: bool = False
        self._loop_task: asyncio.Task | None = None
        self._collector_item_counts: dict[str, int] = {}

        # Build shared infrastructure
        self._db = Database(config.db_path)
        self._cursor_state = CursorState(config.db_path)

        self._registry_client = RegistryClient(
            registry_url=config.registry_url,
            api_key=config.registry_api_key,
        )
        self._summarizer = Summarizer(
            backend=config.summarizer_backend,
            ollama_url=config.ollama_url,
            ollama_model=config.ollama_model,
            anthropic_api_key=config.anthropic_api_key,
        )
        self._dispatcher = Dispatcher(
            registry_client=self._registry_client,
            routing=config.routing,
            api_key=os.environ.get("MCP_API_KEY", ""),
            node_hostname=config.node_hostname,
        )

        self._collectors: list[BaseCollector] = self._build_collectors()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run_cycle(self) -> RunResult:
        """Execute one full collect → process → dispatch cycle.

        Returns:
            :class:`RunResult` with statistics for this cycle.
        """
        run_id = self._db.start_run(self.config.agent_id)
        t_start = time.monotonic()
        result = RunResult(run_id=run_id)

        # 1. Collect
        all_items: list[CollectedItem] = []
        for collector in self._collectors:
            try:
                available = await collector.is_available()
                if not available:
                    logger.debug("Collector %s not available; skipping", collector.name)
                    continue

                stored_cursor = self._cursor_state.get_cursor(
                    collector.name, collector.name
                )
                items = await collector.collect(cursor=stored_cursor)
                all_items.extend(items)
                self._collector_item_counts[collector.name] = len(items)
                logger.info("Collector %s: %d items", collector.name, len(items))
            except Exception as exc:  # noqa: BLE001
                logger.error("Collector %s error: %s", collector.name, exc)
                result.errors += 1

        result.items_collected = len(all_items)

        if not all_items:
            logger.debug("No items collected this cycle")
            duration_ms = int((time.monotonic() - t_start) * 1000)
            result.duration_ms = duration_ms
            self._db.finish_run(
                run_id, 0, 0, 0, result.errors, duration_ms
            )
            self._last_run_result = result
            self._last_run_at = _now_iso()
            self._persist_cursors()
            return result

        # 2. Chunk
        chunks = chunk_items(all_items, chunk_size_tokens=self.config.chunk_size_tokens)
        # Cap to prevent runaway
        if len(chunks) > self.config.max_chunks_per_cycle:
            logger.warning(
                "Capping chunks from %d to %d", len(chunks), self.config.max_chunks_per_cycle
            )
            chunks = chunks[: self.config.max_chunks_per_cycle]
        result.chunks_created = len(chunks)

        # 3. Summarize
        if self.config.summarize_enabled:
            summarized = await self._summarizer.summarize_batch(chunks)
        else:
            from ingestor.pipeline.scorer import classify_chunk, score_chunk
            from ingestor.pipeline.summarizer import SummarizedChunk
            from ingestor.pipeline.summarizer import _timestamp_range, _extractive_summary  # noqa: PLC0415
            summarized = []
            for ch in chunks:
                es = _extractive_summary(ch)
                summarized.append(SummarizedChunk(
                    summary=es["summary"],
                    key_facts=es["key_facts"],
                    recommended_action=es["recommended_action"],
                    score=score_chunk(ch),
                    classification=classify_chunk(ch),
                    sources=list(ch.sources),
                    timestamp_range=_timestamp_range(ch),
                    source_chunk=ch,
                ))

        # 4. Dispatch
        dispatch_results = await self._dispatcher.dispatch_batch(summarized)

        for dr in dispatch_results:
            # Pick matching summarized chunk for DB logging
            idx = dispatch_results.index(dr)
            sc = summarized[idx]
            self._db.log_dispatch(
                run_id=run_id,
                capability=dr.capability,
                mcp_instance_id=dr.mcp_instance_id,
                classification=sc.classification,
                score=sc.score,
                summary=sc.summary,
                success=dr.success,
                error=dr.error,
                duration_ms=dr.duration_ms,
            )
            if dr.success:
                result.chunks_dispatched += 1
            else:
                result.errors += 1

        # 5. Persist cursors
        self._persist_cursors()

        duration_ms = int((time.monotonic() - t_start) * 1000)
        result.duration_ms = duration_ms

        self._db.finish_run(
            run_id,
            result.items_collected,
            result.chunks_created,
            result.chunks_dispatched,
            result.errors,
            duration_ms,
        )

        self._last_run_result = result
        self._last_run_at = _now_iso()
        logger.info(
            "Run complete: %d items, %d chunks, %d dispatched, %d errors, %dms",
            result.items_collected,
            result.chunks_created,
            result.chunks_dispatched,
            result.errors,
            duration_ms,
        )
        return result

    async def start(self) -> None:
        """Start the periodic agent loop.

        Schedules :meth:`run_cycle` to execute every
        ``config.run_interval_seconds`` seconds.
        """
        self._running = True
        self._start_time = time.monotonic()
        logger.info(
            "IngestorAgent %s starting (interval=%ds)",
            self.config.agent_id,
            self.config.run_interval_seconds,
        )
        while self._running:
            try:
                await self.run_cycle()
            except Exception as exc:  # noqa: BLE001
                logger.error("Unhandled error in run_cycle: %s", exc, exc_info=True)
            if self._running:
                await asyncio.sleep(self.config.run_interval_seconds)

    async def stop(self) -> None:
        """Signal the agent loop to stop after the current cycle completes."""
        logger.info("IngestorAgent stopping…")
        self._running = False
        if self._loop_task and not self._loop_task.done():
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass

    def get_status(self) -> dict[str, Any]:
        """Return runtime status for the ``GET /status`` endpoint."""
        last_run = self._last_run_result
        totals = self._db.get_totals(self.config.agent_id)
        registry_reachable = False  # async check not available here synchronously

        collectors_info: dict[str, dict] = {}
        for collector in self._collectors:
            collectors_info[collector.name] = {
                "last_cursor": self._cursor_state.get_cursor(
                    collector.name, collector.name
                ) or "",
                "items_last_run": self._collector_item_counts.get(collector.name, 0),
            }

        return {
            "last_run": {
                "at": self._last_run_at,
                "items_collected": last_run.items_collected if last_run else 0,
                "chunks_created": last_run.chunks_created if last_run else 0,
                "chunks_dispatched": last_run.chunks_dispatched if last_run else 0,
                "errors": last_run.errors if last_run else 0,
                "duration_ms": last_run.duration_ms if last_run else 0,
            },
            "totals": totals,
            "collectors": collectors_info,
            "dispatcher": {
                "by_capability": self._db.get_dispatch_by_capability(),
                "registry_reachable": registry_reachable,
            },
        }

    @property
    def uptime_seconds(self) -> int:
        """Seconds since the agent was instantiated."""
        return int(time.monotonic() - self._start_time)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _build_collectors(self) -> list[BaseCollector]:
        """Instantiate all enabled collectors from the config."""
        collectors: list[BaseCollector] = []
        enabled = set(self.config.enabled_collectors)

        if "journald" in enabled:
            collectors.append(JournaldCollector())
        if "syslog" in enabled:
            collectors.append(SyslogCollector())
        if "file" in enabled and self.config.file_globs:
            collectors.append(FileCollector(globs=self.config.file_globs))
        if "metrics" in enabled:
            collectors.append(MetricsCollector())
        if "cloudwatch" in enabled or self.config.cloudwatch_enabled:
            if self.config.cloudwatch_log_groups:
                collectors.append(CloudWatchCollector(
                    log_groups=self.config.cloudwatch_log_groups,
                    region=self.config.aws_region,
                ))

        logger.info(
            "Enabled collectors: %s",
            [c.name for c in collectors],
        )
        return collectors

    def _persist_cursors(self) -> None:
        """Save the current cursor of each collector to the database."""
        for collector in self._collectors:
            cursor = collector.get_cursor()
            if cursor:
                self._cursor_state.set_cursor(
                    collector.name, collector.name, cursor
                )


def _now_iso() -> str:
    """Return the current UTC time as an ISO 8601 string."""
    from datetime import datetime, timezone
    return datetime.now(tz=timezone.utc).isoformat()
