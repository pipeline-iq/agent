"""Manual ingest trigger endpoints."""

import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router = APIRouter(prefix="/ingest", tags=["ingest"])


class FileIngestRequest(BaseModel):
    """Request body for ``POST /ingest/file``."""

    path: str
    """Absolute path to the file to ingest."""

    capability: str = "log.analysis.summarize"
    """Target MCP capability for this file's content."""


@router.post("/trigger")
async def trigger(request: Request) -> dict:
    """Run one full ingest cycle immediately.

    Returns:
        Cycle statistics (:class:`RunResult` as dict).
    """
    agent = request.app.state.agent
    result = await agent.run_cycle()
    return {
        "items_collected": result.items_collected,
        "chunks_created": result.chunks_created,
        "chunks_dispatched": result.chunks_dispatched,
        "errors": result.errors,
        "duration_ms": result.duration_ms,
        "run_id": result.run_id,
    }


@router.post("/file")
async def ingest_file(body: FileIngestRequest, request: Request) -> dict:
    """Ingest a single file immediately, routing to the specified capability.

    Args:
        body: JSON body with ``path`` and ``capability``.

    Returns:
        Dispatch result dict.

    Raises:
        HTTPException: 400 if the file does not exist or is not readable.
        HTTPException: 500 if dispatch fails.
    """
    agent = request.app.state.agent

    if not Path(body.path).exists():
        raise HTTPException(status_code=400, detail=f"File not found: {body.path}")
    if not os.access(body.path, os.R_OK):
        raise HTTPException(status_code=400, detail=f"File not readable: {body.path}")

    from ingestor.collectors.file import FileCollector
    from ingestor.pipeline.chunker import chunk_items
    from ingestor.pipeline.summarizer import _extractive_summary, _timestamp_range
    from ingestor.pipeline.scorer import classify_chunk, score_chunk
    from ingestor.pipeline.summarizer import SummarizedChunk

    collector = FileCollector(globs=[body.path])
    items = await collector.collect()

    if not items:
        return {"dispatched": 0, "message": "No new content in file"}

    chunks = chunk_items(items, chunk_size_tokens=agent.config.chunk_size_tokens)

    # Override classification to route to the requested capability
    summarized_chunks = await agent._summarizer.summarize_batch(chunks)

    dispatched = 0
    errors = 0

    for sc in summarized_chunks:
        # Override routing for this specific file ingest
        original_routing = agent._dispatcher.routing.copy()
        agent._dispatcher.routing = {sc.classification: body.capability}
        result = await agent._dispatcher.dispatch(sc)
        agent._dispatcher.routing = original_routing

        if result.success:
            dispatched += 1
        else:
            errors += 1

    return {
        "file": body.path,
        "capability": body.capability,
        "items_collected": len(items),
        "chunks": len(summarized_chunks),
        "dispatched": dispatched,
        "errors": errors,
    }
