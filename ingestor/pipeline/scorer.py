"""Scorer and classifier for pipeline chunks."""

import re

from .chunker import Chunk

_LEVEL_BASE_SCORE: dict[str, float] = {
    "error": 1.0,
    "warn": 0.6,
    "info": 0.2,
    "debug": 0.1,
}

_ERROR_KEYWORDS = re.compile(
    r"\b(error|exception|traceback|critical|fatal|fail(?:ed|ure)?|panic|"
    r"oom|killed|segfault|timeout|deadlock|corrupt)\b",
    re.IGNORECASE,
)

_WARN_KEYWORDS = re.compile(
    r"\b(warn(?:ing)?|deprecat|retry|slow|latency|degraded|unavailable|"
    r"disconnect(?:ed)?|refused|reset)\b",
    re.IGNORECASE,
)

_METRIC_KEYWORDS = re.compile(
    r"\b(cpu|memory|mem|disk|load\s+avg|threshold|usage|percent|%)\b",
    re.IGNORECASE,
)


def score_chunk(chunk: Chunk) -> float:
    """Score a chunk from 0.0 (noise) to 1.0 (critical).

    The score is a weighted composite of:

    * **Level distribution** — each item contributes its base level score.
    * **Error keyword density** — extra weight for error/exception keywords.
    * **Repetition penalty** — duplicate lines reduce the final score.

    Args:
        chunk: The :class:`Chunk` to score.

    Returns:
        Float in ``[0.0, 1.0]``.
    """
    if not chunk.items:
        return 0.0

    # Base score from level distribution
    level_sum = sum(
        _LEVEL_BASE_SCORE.get(item.level, 0.2) for item in chunk.items
    )
    base = level_sum / len(chunk.items)

    # Keyword density boost
    content = chunk.content
    line_count = max(1, content.count("\n") + 1)
    error_hits = len(_ERROR_KEYWORDS.findall(content))
    keyword_density = min(1.0, error_hits / line_count * 2)

    # Repetition penalty — count unique lines vs total lines
    lines = [ln for ln in content.splitlines() if ln.strip()]
    unique_ratio = len(set(lines)) / max(1, len(lines))
    repetition_penalty = 1.0 - (0.3 * (1.0 - unique_ratio))

    score = (base * 0.6 + keyword_density * 0.4) * repetition_penalty
    return min(1.0, max(0.0, score))


def classify_chunk(chunk: Chunk) -> str:
    """Classify a chunk into a routing category.

    Categories (in priority order):

    * ``"metrics.alert"``  — source is ``"metrics"`` (threshold breach)
    * ``"logs.error"``     — contains error/exception/traceback keywords
    * ``"logs.warn"``      — contains warning/degraded keywords
    * ``"logs.info"``      — everything else

    Args:
        chunk: The :class:`Chunk` to classify.

    Returns:
        Routing category string.
    """
    # Metrics source takes precedence
    if "metrics" in chunk.sources:
        return "metrics.alert"

    content = chunk.content

    # Dominant level short-circuit
    if chunk.dominant_level == "error":
        return "logs.error"

    # Keyword-based classification
    if _ERROR_KEYWORDS.search(content):
        return "logs.error"
    if chunk.dominant_level == "warn" or _WARN_KEYWORDS.search(content):
        return "logs.warn"

    return "logs.info"
