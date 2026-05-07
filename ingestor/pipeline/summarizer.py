"""Summarizer — reduces chunks to concise, operator-ready summaries."""

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx

from .chunker import Chunk
from .scorer import classify_chunk, score_chunk

logger = logging.getLogger(__name__)

_OLLAMA_TIMEOUT = 30.0   # seconds
_CLAUDE_TIMEOUT = 30.0


@dataclass
class SummarizedChunk:
    """A chunk that has been processed through the summarization pipeline."""

    summary: str
    key_facts: list[str]
    recommended_action: str
    score: float
    classification: str    # from scorer.classify_chunk
    sources: list[str]
    timestamp_range: tuple[str, str]  # (earliest, latest)
    source_chunk: Chunk


class Summarizer:
    """Summarize pipeline chunks before dispatch.

    Tries summarization backends in order:

    1. **Ollama** (local, fast, free) — POST ``/api/generate``
    2. **Claude** (cloud, requires ``ANTHROPIC_API_KEY``) — Anthropic Messages API
    3. **Extractive fallback** — first + last lines per source, all error lines

    The summarizer *never raises* — if all backends fail it falls back to the
    extractive method, which operates purely on string manipulation.
    """

    def __init__(
        self,
        backend: str = "ollama",
        ollama_url: str = "http://localhost:11434",
        ollama_model: str = "llama3:8b",
        anthropic_api_key: str = "",
    ) -> None:
        """Create a Summarizer.

        Args:
            backend:           Preferred backend: ``"ollama"``, ``"claude"``,
                               or ``"none"`` (extractive only).
            ollama_url:        Base URL for a local Ollama instance.
            ollama_model:      Model tag to use with Ollama.
            anthropic_api_key: Anthropic API key for Claude fallback.
        """
        self.backend = backend
        self.ollama_url = ollama_url.rstrip("/")
        self.ollama_model = ollama_model
        self.anthropic_api_key = anthropic_api_key

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def summarize(self, chunk: Chunk) -> SummarizedChunk:
        """Summarize a single chunk.

        Tries the configured backend first, then falls through to extractive
        summarization if the backend is unreachable or returns an error.

        Args:
            chunk: The :class:`Chunk` to summarize.

        Returns:
            A :class:`SummarizedChunk` — never raises.
        """
        score = score_chunk(chunk)
        classification = classify_chunk(chunk)

        ts_range = _timestamp_range(chunk)

        result: dict | None = None

        if self.backend == "ollama":
            result = await self._try_ollama(chunk)
            if result is None and self.anthropic_api_key:
                result = await self._try_claude(chunk)
        elif self.backend == "claude":
            if self.anthropic_api_key:
                result = await self._try_claude(chunk)
            if result is None:
                result = await self._try_ollama(chunk)
        # backend == "none" → skip to extractive

        if result is None:
            result = _extractive_summary(chunk)

        return SummarizedChunk(
            summary=result.get("summary", ""),
            key_facts=result.get("key_facts", []),
            recommended_action=result.get("recommended_action", "Monitor and investigate."),
            score=score,
            classification=classification,
            sources=list(chunk.sources),
            timestamp_range=ts_range,
            source_chunk=chunk,
        )

    async def summarize_batch(self, chunks: list[Chunk]) -> list[SummarizedChunk]:
        """Summarize multiple chunks with a concurrency limit of 3.

        Args:
            chunks: List of :class:`Chunk` objects.

        Returns:
            List of :class:`SummarizedChunk` in the same order as *chunks*.
        """
        semaphore = asyncio.Semaphore(3)

        async def _bounded(c: Chunk) -> SummarizedChunk:
            async with semaphore:
                return await self.summarize(c)

        return await asyncio.gather(*[_bounded(c) for c in chunks])

    # ------------------------------------------------------------------
    # Backend implementations
    # ------------------------------------------------------------------

    async def _try_ollama(self, chunk: Chunk) -> dict | None:
        """Attempt summarization via Ollama ``/api/generate``."""
        prompt = _build_prompt(chunk)
        payload = {
            "model": self.ollama_model,
            "prompt": prompt,
            "stream": False,
        }
        try:
            async with httpx.AsyncClient(timeout=_OLLAMA_TIMEOUT) as client:
                resp = await client.post(
                    f"{self.ollama_url}/api/generate",
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()
                text = data.get("response", "")
                return _parse_llm_response(text)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Ollama summarization failed: %s", exc)
            return None

    async def _try_claude(self, chunk: Chunk) -> dict | None:
        """Attempt summarization via Anthropic Claude Messages API."""
        prompt = _build_prompt(chunk)
        headers = {
            "x-api-key": self.anthropic_api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload = {
            "model": "claude-3-haiku-20240307",
            "max_tokens": 512,
            "messages": [{"role": "user", "content": prompt}],
        }
        try:
            async with httpx.AsyncClient(timeout=_CLAUDE_TIMEOUT) as client:
                resp = await client.post(
                    "https://api.anthropic.com/v1/messages",
                    headers=headers,
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()
                text = data["content"][0]["text"]
                return _parse_llm_response(text)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Claude summarization failed: %s", exc)
            return None


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def _build_prompt(chunk: Chunk) -> str:
    """Build a summarization prompt for an LLM."""
    excerpt = chunk.content[:3000]
    return (
        "You are an expert SRE analyzing system logs. Summarize the following log chunk "
        "in 2-3 sentences, list up to 5 key facts as bullet points, and recommend one "
        "concrete operator action. Reply in JSON with keys: "
        '"summary", "key_facts" (array of strings), "recommended_action" (string).\n\n'
        f"LOG CHUNK:\n{excerpt}"
    )


def _parse_llm_response(text: str) -> dict | None:
    """Extract JSON from an LLM response, handling markdown code fences."""
    # Strip markdown code fences
    text = re.sub(r"```(?:json)?\s*", "", text).strip().rstrip("```").strip()

    # Try direct JSON parse
    try:
        data = json.loads(text)
        if isinstance(data, dict) and "summary" in data:
            return {
                "summary": str(data.get("summary", "")),
                "key_facts": [str(f) for f in data.get("key_facts", [])[:5]],
                "recommended_action": str(data.get("recommended_action", "")),
            }
    except (json.JSONDecodeError, TypeError):
        pass

    # Fallback: try to find JSON object in the text
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        try:
            data = json.loads(m.group(0))
            if isinstance(data, dict) and "summary" in data:
                return {
                    "summary": str(data.get("summary", "")),
                    "key_facts": [str(f) for f in data.get("key_facts", [])[:5]],
                    "recommended_action": str(data.get("recommended_action", "")),
                }
        except (json.JSONDecodeError, TypeError):
            pass

    return None


def _extractive_summary(chunk: Chunk) -> dict:
    """Build a minimal extractive summary without an LLM.

    Takes the first and last line of each source group, plus all lines
    containing error/exception keywords, truncated to 500 characters.
    """
    error_pattern = re.compile(
        r"\b(error|exception|traceback|critical|fatal|fail|panic)\b",
        re.IGNORECASE,
    )

    by_source: dict[str, list[str]] = {}
    for item in chunk.items:
        by_source.setdefault(item.source, []).append(item.content)

    selected: list[str] = []
    error_lines: list[str] = []

    for source, lines in by_source.items():
        if lines:
            selected.append(lines[0])
            if len(lines) > 1:
                selected.append(lines[-1])
        for ln in lines:
            if error_pattern.search(ln):
                error_lines.append(ln)

    combined = "\n".join(error_lines[:5] + selected)[:500]

    level_counts: dict[str, int] = {}
    for item in chunk.items:
        level_counts[item.level] = level_counts.get(item.level, 0) + 1

    summary = (
        f"Extractive summary: {len(chunk.items)} items from "
        f"{', '.join(chunk.sources)}. "
        f"Level distribution: {level_counts}."
    )
    key_facts = [ln.strip()[:120] for ln in (error_lines[:3] + selected[:2]) if ln.strip()][:5]
    recommended_action = (
        "Review the highlighted log lines and investigate the root cause."
    )

    return {
        "summary": summary,
        "key_facts": key_facts,
        "recommended_action": recommended_action,
    }


def _timestamp_range(chunk: Chunk) -> tuple[str, str]:
    """Return (earliest, latest) ISO timestamps from a chunk."""
    timestamps = [item.timestamp for item in chunk.items if item.timestamp]
    if not timestamps:
        now = datetime.now(tz=timezone.utc).isoformat()
        return (now, now)
    return (min(timestamps), max(timestamps))
