"""Command-line interface for the ingestor-agent service."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys

import httpx
from dotenv import load_dotenv


def _setup_logging(level: str = "info") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )


def _load_env() -> None:
    """Load .env from the current directory or /opt/ingestor-agent/.env."""
    for candidate in (".env", "/opt/ingestor-agent/.env"):
        if os.path.exists(candidate):
            load_dotenv(candidate)
            break


def _get_api_base() -> str:
    port = int(os.environ.get("HTTP_PORT", "8300"))
    return f"http://localhost:{port}"


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_start(args: argparse.Namespace) -> None:
    """Start the agent loop and FastAPI server (blocking)."""
    _load_env()
    _setup_logging(os.environ.get("LOG_LEVEL", "info"))
    import uvicorn
    from ingestor.agent import AgentConfig, IngestorAgent
    from api.app import create_app

    config = AgentConfig.from_env()
    agent = IngestorAgent(config)
    app = create_app(agent=agent)

    uvicorn.run(
        app,
        host="0.0.0.0",
        port=config.http_port,
        log_level=config.log_level.lower(),
    )


def cmd_stop(args: argparse.Namespace) -> None:
    """Send SIGTERM to the running ingestor process (best-effort)."""
    pid_file = "/tmp/ingestor.pid"
    if not os.path.exists(pid_file):
        print("No PID file found at /tmp/ingestor.pid")
        sys.exit(1)
    with open(pid_file) as fh:
        pid = int(fh.read().strip())
    try:
        os.kill(pid, signal.SIGTERM)
        print(f"Sent SIGTERM to PID {pid}")
    except ProcessLookupError:
        print(f"Process {pid} not found")
        sys.exit(1)


def cmd_status(args: argparse.Namespace) -> None:
    """Print the agent status from the running HTTP API."""
    _load_env()
    base = _get_api_base()
    try:
        resp = httpx.get(f"{base}/status", timeout=5.0)
        resp.raise_for_status()
        data = resp.json()
        print(json.dumps(data, indent=2))
    except httpx.RequestError as exc:
        print(f"Cannot connect to ingestor API at {base}: {exc}", file=sys.stderr)
        sys.exit(1)


def cmd_run_once(args: argparse.Namespace) -> None:
    """Run one full ingest cycle and exit (useful for cron)."""
    _load_env()
    _setup_logging(os.environ.get("LOG_LEVEL", "info"))
    from ingestor.agent import AgentConfig, IngestorAgent

    async def _run() -> None:
        config = AgentConfig.from_env()
        agent = IngestorAgent(config)
        result = await agent.run_cycle()
        print(
            f"Run complete: {result.items_collected} items collected, "
            f"{result.chunks_created} chunks, "
            f"{result.chunks_dispatched} dispatched, "
            f"{result.errors} errors, "
            f"{result.duration_ms}ms"
        )

    asyncio.run(_run())


def cmd_tail(args: argparse.Namespace) -> None:
    """Stream collected items to stdout in debug mode (no dispatch)."""
    _load_env()
    _setup_logging("debug")
    from ingestor.agent import AgentConfig, IngestorAgent

    async def _tail() -> None:
        config = AgentConfig.from_env()
        config.summarize_enabled = False
        agent = IngestorAgent(config)

        print("Tailing collected items (Ctrl-C to stop)…\n")
        while True:
            for collector in agent._collectors:
                if not await collector.is_available():
                    continue
                cursor = agent._cursor_state.get_cursor(
                    collector.name, collector.name
                )
                items = await collector.collect(cursor=cursor)
                for item in items:
                    print(
                        f"[{item.timestamp}] [{item.level.upper():5s}] "
                        f"[{collector.name}] {item.content[:200]}"
                    )
                if items:
                    agent._cursor_state.set_cursor(
                        collector.name,
                        collector.name,
                        collector.get_cursor(),
                    )
            await asyncio.sleep(2)

    try:
        asyncio.run(_tail())
    except KeyboardInterrupt:
        pass


def cmd_test_dispatch(args: argparse.Namespace) -> None:
    """Collect + summarize + print the dispatch payload WITHOUT sending."""
    _load_env()
    _setup_logging(os.environ.get("LOG_LEVEL", "info"))
    from ingestor.agent import AgentConfig, IngestorAgent
    from ingestor.pipeline.chunker import chunk_items
    from ingestor.dispatcher import _build_payload

    async def _test() -> None:
        config = AgentConfig.from_env()
        agent = IngestorAgent(config)

        all_items = []
        for collector in agent._collectors:
            if not await collector.is_available():
                continue
            cursor = agent._cursor_state.get_cursor(
                collector.name, collector.name
            )
            items = await collector.collect(cursor=cursor)
            all_items.extend(items)
            print(f"Collector '{collector.name}': {len(items)} items")

        if not all_items:
            print("No items collected.")
            return

        chunks = chunk_items(all_items, chunk_size_tokens=config.chunk_size_tokens)
        chunks = chunks[: config.max_chunks_per_cycle]
        print(f"\nChunks: {len(chunks)}")

        summarized = await agent._summarizer.summarize_batch(chunks)

        for i, sc in enumerate(summarized, 1):
            capability = config.routing.get(sc.classification, "log.analysis.summarize")
            payload = _build_payload(sc, capability, config.node_hostname)
            print(f"\n--- Chunk {i}/{len(summarized)} ({sc.classification}) ---")
            print(json.dumps(payload, indent=2))

    asyncio.run(_test())


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def main() -> None:
    """Entry point for the ``ingestor`` CLI command."""
    parser = argparse.ArgumentParser(
        prog="ingestor",
        description="Pipeline-IQ Ingestor Agent CLI",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("start", help="Start the agent loop + API server")
    subparsers.add_parser("stop", help="Stop the running agent")
    subparsers.add_parser("status", help="Print agent status")
    subparsers.add_parser(
        "run-once", help="Run one ingest cycle and exit (cron-friendly)"
    )
    subparsers.add_parser(
        "tail", help="Stream collected items to stdout (debug mode)"
    )
    subparsers.add_parser(
        "test-dispatch",
        help="Collect + summarize + print payload WITHOUT dispatching",
    )

    args = parser.parse_args()

    dispatch = {
        "start": cmd_start,
        "stop": cmd_stop,
        "status": cmd_status,
        "run-once": cmd_run_once,
        "tail": cmd_tail,
        "test-dispatch": cmd_test_dispatch,
    }
    dispatch[args.command](args)


if __name__ == "__main__":
    main()
