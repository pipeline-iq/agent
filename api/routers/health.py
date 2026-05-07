"""Health check endpoint."""

from fastapi import APIRouter, Request

router = APIRouter()


@router.get("/health", tags=["observability"])
async def health(request: Request) -> dict:
    """Return agent health and connectivity status.

    Returns:
        JSON dict with status, agent identity, uptime, collector availability,
        registry reachability, and the timestamp of the last run.
    """
    agent = request.app.state.agent
    config = agent.config

    # Check each collector availability
    collector_status: dict[str, bool] = {}
    for collector in agent._collectors:
        try:
            collector_status[collector.name] = await collector.is_available()
        except Exception:  # noqa: BLE001
            collector_status[collector.name] = False

    registry_reachable = await agent._registry_client.is_available()

    return {
        "status": "ok",
        "agent_id": config.agent_id,
        "node": config.node_hostname,
        "uptime_seconds": agent.uptime_seconds,
        "collectors": collector_status,
        "registry_reachable": registry_reachable,
        "last_run_at": agent._last_run_at or None,
    }
