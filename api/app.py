"""FastAPI application factory for the ingestor-agent HTTP API."""

import asyncio
import logging

from fastapi import FastAPI

from api.routers import health, ingest, status
from ingestor.agent import IngestorAgent, AgentConfig

logger = logging.getLogger(__name__)


def create_app(agent: IngestorAgent | None = None) -> FastAPI:
    """Create and configure the FastAPI application.

    Args:
        agent: Pre-configured :class:`IngestorAgent`.  If ``None``, one is
               created from environment variables on startup.

    Returns:
        Configured :class:`FastAPI` application.
    """
    app = FastAPI(
        title="Ingestor Agent",
        description="Pipeline-IQ data collection and routing agent",
        version="0.1.0",
    )

    app.include_router(health.router)
    app.include_router(ingest.router)
    app.include_router(status.router)

    @app.on_event("startup")
    async def _startup() -> None:
        if agent is not None:
            app.state.agent = agent
        else:
            config = AgentConfig.from_env()
            app.state.agent = IngestorAgent(config)

        # Start the background agent loop
        loop = asyncio.get_event_loop()
        app.state.agent_task = loop.create_task(app.state.agent.start())
        logger.info("Ingestor agent loop started")

    @app.on_event("shutdown")
    async def _shutdown() -> None:
        if hasattr(app.state, "agent"):
            await app.state.agent.stop()
        if hasattr(app.state, "agent_task"):
            app.state.agent_task.cancel()
            try:
                await app.state.agent_task
            except asyncio.CancelledError:
                pass
        logger.info("Ingestor agent stopped")

    return app
