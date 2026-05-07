"""Dispatcher — routes summarized chunks to MCP servers via the registry."""

import asyncio
import logging
import time
from dataclasses import dataclass, field

import httpx

from ingestor.pipeline.summarizer import SummarizedChunk
from ingestor.registry_client import RegistryClient, RegistryUnavailableError

logger = logging.getLogger(__name__)

_MCP_TIMEOUT = 15.0  # seconds per dispatch attempt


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
        routing: dict[str, str],
        api_key: str,
        node_hostname: str = "",
        max_retries: int = 3,
        retry_delay: float = 2.0,
    ) -> None:
        """Create a Dispatcher.

        Args:
            registry_client: Configured :class:`RegistryClient` instance.
            routing:         Mapping from classification → capability name.
            api_key:         API key sent as ``X-API-Key`` to the MCP server.
            node_hostname:   Hostname of this node (embedded in payloads).
            max_retries:     Maximum retry attempts per dispatch.
            retry_delay:     Seconds to wait between retries.
        """
        self.registry_client = registry_client
        self.routing = routing
        self.api_key = api_key
        self.node_hostname = node_hostname
        self.max_retries = max_retries
        self.retry_delay = retry_delay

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
        capability = self.routing.get(chunk.classification, "log.analysis.summarize")
        start_ms = _now_ms()

        # Resolve route
        try:
            route = await self.registry_client.get_route(capability)
        except RegistryUnavailableError as exc:
            duration = _now_ms() - start_ms
            logger.warning("Registry unavailable for capability '%s': %s", capability, exc)
            return DispatchResult(
                success=False,
                capability=capability,
                mcp_instance_id="",
                mcp_response={},
                duration_ms=duration,
                error=str(exc),
            )

        mcp_url = _build_mcp_url(route)
        payload = _build_payload(chunk, capability, self.node_hostname)

        for attempt in range(1, self.max_retries + 1):
            result = await self._post_to_mcp(
                mcp_url=mcp_url,
                payload=payload,
                capability=capability,
                mcp_instance_id=route.get("instance_id", ""),
                start_ms=start_ms,
            )
            if result.success:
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
    """Construct the MCP base URL from a registry route dict."""
    address = route.get("address", "localhost")
    port = route.get("port", 8100)
    scheme = "https" if route.get("tls", False) else "http"
    return f"{scheme}://{address}:{port}"


def _build_payload(
    chunk: SummarizedChunk,
    capability: str,
    node_hostname: str,
) -> dict:
    """Build the JSON payload for ``POST /mcp/message``."""
    return {
        "tool": capability,
        "params": {
            "intent": chunk.recommended_action,
            "context": [
                {
                    "summary": chunk.summary,
                    "key_facts": chunk.key_facts,
                    "sources": chunk.sources,
                    "score": round(chunk.score, 4),
                    "timestamp_range": list(chunk.timestamp_range),
                    "node": node_hostname,
                    "classification": chunk.classification,
                }
            ],
        },
    }


def _now_ms() -> int:
    """Current time in milliseconds."""
    return int(time.monotonic() * 1000)
