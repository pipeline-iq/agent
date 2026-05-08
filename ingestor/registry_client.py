"""Registry client — resolves MCP capability routes from pipeline-iq registry."""

import logging

import httpx

logger = logging.getLogger(__name__)

_TIMEOUT = 5.0  # seconds


class RegistryUnavailableError(Exception):
    """Raised when the pipeline-iq registry cannot be reached."""


class RegistryClient:
    """Lightweight HTTP client for the pipeline-iq capability registry.

    Only uses ``GET /route/{capability}`` for routing lookups and
    ``GET /health`` for availability checks.
    """

    def __init__(self, registry_url: str, api_key: str) -> None:
        """Create a RegistryClient.

        Args:
            registry_url: Base URL of the pipeline-iq registry
                          (e.g. ``"http://localhost:8200"``).
            api_key:      API key sent as the ``X-API-Key`` header.
        """
        self.registry_url = registry_url.rstrip("/")
        self.api_key = api_key

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def get_route(self, capability: str) -> dict:
        """Look up the MCP endpoint for *capability*.

        Args:
            capability: Dot-notation capability name
                        (e.g. ``"ansible.playbook.generate"``).

        Returns:
            Dict with at minimum::

                {
                    "instance_id": str,
                    "address": str,
                    "port": int,
                    "capability": str,
                }

        Raises:
            :class:`RegistryUnavailableError`: If the registry is unreachable
                or returns a non-2xx response.
        """
        url = f"{self.registry_url}/v1/route/{capability}"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.get(url, headers=self._headers())
                if resp.status_code == 404:
                    raise RegistryUnavailableError(
                        f"No route found for capability '{capability}'"
                    )
                resp.raise_for_status()
                return resp.json()
        except httpx.RequestError as exc:
            raise RegistryUnavailableError(
                f"Registry unreachable at {self.registry_url}: {exc}"
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise RegistryUnavailableError(
                f"Registry returned {exc.response.status_code} for {url}"
            ) from exc

    async def get_route_for_role(self, node_role: str, classification: str) -> dict:
        """Resolve a route using server-side routing rules.

        Calls ``GET /route?role=<node_role>&classification=<classification>``.
        The registry looks up its central ``/routing/rules`` table in etcd,
        resolves the capability, then returns the MCP endpoint — same shape
        as :meth:`get_route` but with ``capability`` resolved server-side.

        Args:
            node_role:      Role of this node (render|storage|license|generic).
            classification: Chunk classification from the scorer
                            (logs.error|logs.warn|metrics.alert|logs.info).

        Returns:
            Dict::

                {
                    "instance_id": str,
                    "address": str,
                    "port": int,
                    "capability": str,   # resolved by registry
                }

        Raises:
            :class:`RegistryUnavailableError`: If the registry is unreachable,
                returns a non-2xx response, or has no rule for the combination.
        """
        url = f"{self.registry_url}/v1/route"
        params = {"role": node_role, "classification": classification}
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.get(url, params=params, headers=self._headers())
                if resp.status_code == 404:
                    raise RegistryUnavailableError(
                        f"No routing rule for role='{node_role}' "
                        f"classification='{classification}'"
                    )
                resp.raise_for_status()
                return resp.json()
        except httpx.RequestError as exc:
            raise RegistryUnavailableError(
                f"Registry unreachable at {self.registry_url}: {exc}"
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise RegistryUnavailableError(
                f"Registry returned {exc.response.status_code} for {url}"
            ) from exc

    async def is_available(self) -> bool:
        """Perform a quick health check against the registry ``/health`` endpoint.

        Returns:
            ``True`` if the registry responds with HTTP 2xx; ``False`` otherwise.
        """
        url = f"{self.registry_url}/health"  # health is at root, no /v1 prefix
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.get(url, headers=self._headers())
                return resp.is_success
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        """Return common request headers."""
        headers: dict[str, str] = {}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        return headers
