"""Summarizer — reduces chunks to concise, operator-ready summaries.

Local LLM backends (Ollama, Claude) have been removed.  All summarization
is extractive: first + last line per source, all error/exception lines,
truncated to 500 chars.  Zero GPU/CPU overhead, no network calls.
"""

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from .chunker import Chunk
from .scorer import classify_chunk, score_chunk

logger = logging.getLogger(__name__)


@dataclass
class SummarizedChunk:
    """A chunk that has been processed through the summarization pipeline."""

    summary: str
    key_facts: list[str]
    recommended_action: str
    score: float
    classification: str
    sources: list[str]
    timestamp_range: tuple[str, str]
    source_chunk: Chunk


class Summarizer:
    """Extractive-only summarizer.

    Produces concise, operator-ready summaries from log chunks without any
    LLM calls.  Safe to run alongside GPU-intensive processes (render farms,
    ML training, etc.) — uses no GPU, no Ollama, no external API.
    """

    def __init__(self, **kwargs) -> None:
        """Accept (and ignore) legacy backend/URL/key kwargs for drop-in compat."""
        if kwargs:
            ignored = ", ".join(kwargs)
            logger.debug("Summarizer: ignoring legacy kwargs: %s", ignored)

    async def summarize(self, chunk: Chunk) -> SummarizedChunk:
        """Summarize a single chunk via extractive method.

        Args:
            chunk: The :class:`Chunk` to summarize.

        Returns:
            A :class:`SummarizedChunk` — never raises.
        """
        score = score_chunk(chunk)
        classification = classify_chunk(chunk)
        ts_range = _timestamp_range(chunk)
        result = _extractive_summary(chunk)

        return SummarizedChunk(
            summary=result["summary"],
            key_facts=result["key_facts"],
            recommended_action=result["recommended_action"],
            score=score,
            classification=classification,
            sources=list(chunk.sources),
            timestamp_range=ts_range,
            source_chunk=chunk,
        )

    async def summarize_batch(self, chunks: list[Chunk]) -> list[SummarizedChunk]:
        """Summarize multiple chunks.

        Args:
            chunks: List of :class:`Chunk` objects.

        Returns:
            List of :class:`SummarizedChunk` in the same order as *chunks*.
        """
        return [await self.summarize(c) for c in chunks]


# ---------------------------------------------------------------------------
# Extractive summary
# ---------------------------------------------------------------------------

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

    for lines in by_source.values():
        if lines:
            selected.append(lines[0])
            if len(lines) > 1:
                selected.append(lines[-1])
        for ln in lines:
            if error_pattern.search(ln):
                error_lines.append(ln)

    level_counts: dict[str, int] = {}
    for item in chunk.items:
        level_counts[item.level] = level_counts.get(item.level, 0) + 1

    summary = (
        f"Extractive summary: {len(chunk.items)} items from "
        f"{', '.join(chunk.sources)}. "
        f"Level distribution: {level_counts}."
    )
    key_facts = [
        ln.strip()[:120]
        for ln in (error_lines[:3] + selected[:2])
        if ln.strip()
    ][:5]

    return {
        "summary": summary,
        "key_facts": key_facts,
        "recommended_action": "Review the highlighted log lines and investigate the root cause.",
    }


def _timestamp_range(chunk: Chunk) -> tuple[str, str]:
    """Return (earliest, latest) ISO timestamps from a chunk."""
    timestamps = [item.timestamp for item in chunk.items if item.timestamp]
    if not timestamps:
        now = datetime.now(tz=timezone.utc).isoformat()
        return (now, now)
    return (min(timestamps), max(timestamps))
