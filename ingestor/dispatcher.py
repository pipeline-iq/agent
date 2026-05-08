"""Dispatcher — routes summarized chunks to MCP servers via the registry."""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

import httpx

from ingestor.pipeline.summarizer import SummarizedChunk
from ingestor.registry_client import RegistryClient, RegistryUnavailableError

if TYPE_CHECKING:
    from ingestor.executor import PlaybookExecutor

logger = logging.getLogger(__name__)

_MCP_TIMEOUT = 15.0  # seconds per dispatch attempt

# Fallback capability when registry has no rule for a (role, classification) pair
_FALLBACK_CAPABILITY = "log.analysis.summarize"


@dataclass
class DispatchResult:
    """Result of a single dispatch attempt."""

    success: bool
    capability: str
    mcp_instance_id: str
    mcp_response: dict
    duration_ms: int
    error: str | None = None


class Dispatcher:
    """Route :class:`SummarizedChunk` objects to MCP servers.

    For each chunk:

    1. Resolve the routing category → capability name from ``routing`` config.
    2. Ask the registry for the MCP endpoint (``GET /route/{capability}``).
    3. POST the summarized payload to ``{mcp_address}/mcp/message``.
    4. Retry up to ``max_retries`` times on transient failures.

    The dispatcher *never raises* — all errors are captured in
    :class:`DispatchResult` and optionally recorded to SQLite by the caller.
    """

    def __init__(
        self,
        registry_client: RegistryClient,
        node_role: str = "generic",
        api_key: str = "",
        node_hostname: str = "",
        max_retries: int = 3,
        retry_delay: float = 2.0,
        executor: Optional["PlaybookExecutor"] = None,
    ) -> None:
        """Create a Dispatcher.

        Args:
            registry_client: Configured :class:`RegistryClient` instance.
            node_role:       Role of this node (render|storage|license|generic).
                             Sent to the registry so it can resolve the correct
                             capability from its central routing rules.
            api_key:         API key sent as ``X-API-Key`` to the MCP server.
            node_hostname:   Hostname of this node (embedded in payloads).
            max_retries:     Maximum retry attempts per dispatch.
            retry_delay:     Seconds to wait between retries.
            executor:        Optional :class:`PlaybookExecutor` for auto-running
                             playbooks returned in MCP responses.
        """
        self.registry_client = registry_client
        self.node_role = node_role
        self.api_key = api_key
        self.node_hostname = node_hostname
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self._executor = executor

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def dispatch(self, chunk: SummarizedChunk) -> DispatchResult:
        """Dispatch one summarized chunk to the appropriate MCP server.

        Args:
            chunk: The :class:`SummarizedChunk` to dispatch.

        Returns:
            :class:`DispatchResult` — never raises.
        """
        start_ms = _now_ms()

        # Ask registry to resolve (node_role, classification) → capability + route
        try:
            route = await self.registry_client.get_route_for_role(
                node_role=self.node_role,
                classification=chunk.classification,
            )
        except RegistryUnavailableError as exc:
            duration = _now_ms() - start_ms
            logger.warning(
                "Registry unavailable for role=%s classification=%s: %s",
                self.node_role, chunk.classification, exc,
            )
            return DispatchResult(
                success=False,
                capability=_FALLBACK_CAPABILITY,
                mcp_instance_id="",
                mcp_response={},
                duration_ms=duration,
                error=str(exc),
            )

        capability = route.get("capability", _FALLBACK_CAPABILITY)

        mcp_url = _build_mcp_url(route)
        payload = _build_payload(chunk, capability, self.node_hostname, self.node_role)

        for attempt in range(1, self.max_retries + 1):
            result = await self._post_to_mcp(
                mcp_url=mcp_url,
                payload=payload,
                capability=capability,
                mcp_instance_id=route.get("instance_id", ""),
                start_ms=start_ms,
            )
            if result.success:
                # If the MCP response contains a playbook, fire-and-forget to executor
                mcp_result = result.mcp_response.get("result", {})
                if self._executor is not None and mcp_result.get("playbook_yaml"):
                    asyncio.create_task(
                        self._executor.execute(
                            playbook_yaml=mcp_result["playbook_yaml"],
                            tool=mcp_result.get("tool", chunk.classification),
                            capability=capability,
                            playbook_hint=mcp_result.get(
                                "playbook_name",
                                mcp_result.get("playbook_hint", "unknown"),
                            ),
                            auto_executable=mcp_result.get("auto_executable", False),
                        )
                    )
                return result
            if attempt < self.max_retries:
                logger.info(
                    "Dispatch attempt %d/%d failed (%s); retrying in %.1fs",
                    attempt,
                    self.max_retries,
                    result.error,
                    self.retry_delay,
                )
                await asyncio.sleep(self.retry_delay)

        return result  # last failure result

    async def dispatch_batch(
        self, chunks: list[SummarizedChunk]
    ) -> list[DispatchResult]:
        """Dispatch multiple chunks with a concurrency limit of 5.

        Args:
            chunks: List of :class:`SummarizedChunk` to dispatch.

        Returns:
            List of :class:`DispatchResult` in the same order as *chunks*.
        """
        semaphore = asyncio.Semaphore(5)

        async def _bounded(c: SummarizedChunk) -> DispatchResult:
            async with semaphore:
                return await self.dispatch(c)

        return await asyncio.gather(*[_bounded(c) for c in chunks])

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    async def _post_to_mcp(
        self,
        mcp_url: str,
        payload: dict,
        capability: str,
        mcp_instance_id: str,
        start_ms: int,
    ) -> DispatchResult:
        """Perform one HTTP POST attempt to the MCP endpoint."""
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "X-MCP-Capability": capability,
        }
        if self.api_key:
            headers["X-API-Key"] = self.api_key

        try:
            async with httpx.AsyncClient(timeout=_MCP_TIMEOUT) as client:
                resp = await client.post(
                    f"{mcp_url}/mcp/message",
                    json=payload,
                    headers=headers,
                )
                resp.raise_for_status()
                duration = _now_ms() - start_ms
                try:
                    mcp_resp = resp.json()
                except Exception:  # noqa: BLE001
                    mcp_resp = {"raw": resp.text[:500]}
                logger.debug(
                    "Dispatched to %s (capability=%s) in %dms",
                    mcp_url,
                    capability,
                    duration,
                )
                return DispatchResult(
                    success=True,
                    capability=capability,
                    mcp_instance_id=mcp_instance_id,
                    mcp_response=mcp_resp,
                    duration_ms=duration,
                )
        except httpx.HTTPStatusError as exc:
            duration = _now_ms() - start_ms
            error_msg = f"HTTP {exc.response.status_code}: {exc.response.text[:200]}"
            logger.warning("MCP dispatch error: %s", error_msg)
            return DispatchResult(
                success=False,
                capability=capability,
                mcp_instance_id=mcp_instance_id,
                mcp_response={},
                duration_ms=duration,
                error=error_msg,
            )
        except Exception as exc:  # noqa: BLE001
            duration = _now_ms() - start_ms
            error_msg = str(exc)
            logger.warning("MCP dispatch exception: %s", error_msg)
            return DispatchResult(
                success=False,
                capability=capability,
                mcp_instance_id=mcp_instance_id,
                mcp_response={},
                duration_ms=duration,
                error=error_msg,
            )


# ------------------------------------------------------------------
# Module-level helpers
# ------------------------------------------------------------------

def _build_mcp_url(route: dict) -> str:
    """Construct the MCP base URL from a registry route dict.

    If the environment variable ``MCP_ADDR_OVERRIDE`` is set it is parsed as
    a comma-separated list of ``private_ip=public_ip`` mappings and used to
    rewrite private addresses to publicly reachable ones.  Useful when the
    ingestor runs outside the MCP VPC during testing.

    Example::

        MCP_ADDR_OVERRIDE=10.0.2.141=52.10.247.45,10.0.2.137=44.255.64.130
    """
    import os as _os
    address = route.get("address", "localhost")
    port = route.get("port", 8100)
    scheme = "https" if route.get("tls", False) else "http"

    override_env = _os.getenv("MCP_ADDR_OVERRIDE", "")
    if override_env:
        overrides = dict(pair.split("=", 1) for pair in override_env.split(",") if "=" in pair)
        address = overrides.get(address, address)

    return f"{scheme}://{address}:{port}"


def _build_payload(
    chunk: SummarizedChunk,
    capability: str,
    node_hostname: str,
    node_role: str = "generic",
) -> dict:
    """Build the JSON payload for ``POST /mcp/message``.

    Merges a base context block with tool-specific required params so that
    MCP servers that enforce input_schema validation don't reject the request.
    """
    context = {
        "summary": chunk.summary,
        "key_facts": chunk.key_facts,
        "sources": chunk.sources,
        "score": round(chunk.score, 4),
        "timestamp_range": list(chunk.timestamp_range),
        "node": node_hostname,
        "node_role": node_role,
        "classification": chunk.classification,
    }

    params = _capability_params(capability, chunk, node_hostname, context)

    return {"tool": capability, "params": params}


def _capability_params(
    capability: str,
    chunk: SummarizedChunk,
    node_hostname: str,
    context: dict,
) -> dict:
    """Return tool-specific params merged with log context for *capability*.

    Each MCP tool has required fields — this mapper derives sensible values
    from the chunk so the ingestor can call any tool without knowing its
    schema in advance.
    """
    import hashlib as _hash

    # Stable synthetic ID from chunk content hash
    chunk_id = _hash.md5(chunk.summary.encode()).hexdigest()[:8]
    log_text = "\n".join(chunk.key_facts) or chunk.summary

    _PARAMS: dict[str, dict] = {
        # mcp-transcode
        "transcode.job.diagnose": {
            "job_id": f"ingestor-{chunk_id}",
            "engine": "ffmpeg",
            "logs": log_text,
        },
        "transcode.job.retry": {
            "job_id": f"ingestor-{chunk_id}",
            "diagnosis": {"failure_type": "unknown", "confidence": chunk.score},
        },
        "transcode.spec.validate": {
            "output_file": next(iter(chunk.sources), "/unknown"),
            "profile": "h264_1080p",
        },
        "transcode.delivery.retry": {
            "source_path": next(iter(chunk.sources), "/unknown"),
            "destination": f"s3://pipeline-iq-delivery/{node_hostname}/",
        },
        # mcp-pipeline
        "pipeline.deadline.risk": {
            "integration": "mock",
            "lookahead_hours": 48,
        },
        "pipeline.asset.diagnose": {
            "asset_id": f"ingestor-{chunk_id}",
            "integration": "mock",
            "logs": log_text,
        },
        "pipeline.review.retry": {
            "review_id": f"ingestor-{chunk_id}",
            "asset_path": next(iter(chunk.sources), "/unknown"),
            "platform": "mock",
        },
        # mcp-storage
        "storage.capacity.remediate": {
            "path": next(iter(chunk.sources), "/"),
        },
        "storage.iops.throttle": {},
        "storage.mount.repair": {
            "mount_point": next(iter(chunk.sources), "/mnt/nas"),
        },
        "storage.quota.enforce": {},
        # mcp-licensing
        "license.server.restart": {
            "server_type": "rlm",
        },
        "license.checkout.recycle": {},
        "license.audit.report": {},
        # generic / fallback
        "ansible.playbook.generate": {
            "intent": chunk.recommended_action,
            "context": [context],
        },
        "log.analysis.summarize": {
            "intent": chunk.recommended_action,
            "context": [context],
        },
    }

    return _PARAMS.get(capability, {"intent": chunk.recommended_action, "context": [context]})


def _now_ms() -> int:
    """Current time in milliseconds."""
    return int(time.monotonic() * 1000)
