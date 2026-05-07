"""Status endpoint."""

from fastapi import APIRouter, Request

router = APIRouter(tags=["observability"])


@router.get("/status")
async def status(request: Request) -> dict:
    """Return detailed runtime status of the agent.

    Returns:
        JSON dict with last run stats, cumulative totals, per-collector
        cursor info, and dispatcher statistics.
    """
    agent = request.app.state.agent
    return agent.get_status()
