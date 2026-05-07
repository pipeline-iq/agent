"""Chunker — groups CollectedItems into token-bounded chunks."""

from dataclasses import dataclass, field

from ingestor.collectors.base import CollectedItem

_LEVEL_PRIORITY: dict[str, int] = {
    "error": 3,
    "warn": 2,
    "info": 1,
    "debug": 0,
}


@dataclass
class Chunk:
    """A group of :class:`CollectedItem` objects bounded by a token estimate."""

    items: list[CollectedItem]
    content: str           # concatenated text of all items
    token_estimate: int
    dominant_level: str    # highest-severity level present in this chunk
    sources: list[str]     # unique source identifiers in this chunk


def _estimate_tokens(text: str) -> int:
    """Estimate token count using the 1 token ≈ 4 chars heuristic."""
    return max(1, len(text) // 4)


def _dominant_level(items: list[CollectedItem]) -> str:
    """Return the highest-severity level across all items."""
    best = "info"
    best_priority = _LEVEL_PRIORITY.get("info", 1)
    for item in items:
        prio = _LEVEL_PRIORITY.get(item.level, 0)
        if prio > best_priority:
            best = item.level
            best_priority = prio
    return best


def chunk_items(
    items: list[CollectedItem],
    chunk_size_tokens: int = 4000,
) -> list[Chunk]:
    """Group *items* into chunks of approximately *chunk_size_tokens*.

    Items from the same source are kept together where possible.
    The function never drops items — if a single item exceeds the chunk
    size it becomes its own chunk.

    Args:
        items:             Flat list of :class:`CollectedItem` to group.
        chunk_size_tokens: Target maximum token count per chunk.

    Returns:
        List of :class:`Chunk` objects, in order of the input items.
    """
    if not items:
        return []

    # Group by source to improve coherence
    by_source: dict[str, list[CollectedItem]] = {}
    for item in items:
        by_source.setdefault(item.source, []).append(item)

    chunks: list[Chunk] = []
    current_items: list[CollectedItem] = []
    current_tokens: int = 0
    current_lines: list[str] = []

    def flush() -> None:
        if not current_items:
            return
        content = "\n".join(current_lines)
        chunks.append(Chunk(
            items=list(current_items),
            content=content,
            token_estimate=_estimate_tokens(content),
            dominant_level=_dominant_level(current_items),
            sources=sorted(set(i.source for i in current_items)),
        ))
        current_items.clear()
        current_lines.clear()

    # Iterate source groups in insertion order
    for source_items in by_source.values():
        for item in source_items:
            item_tokens = _estimate_tokens(item.content)
            if current_tokens + item_tokens > chunk_size_tokens and current_items:
                flush()
                current_tokens = 0
            current_items.append(item)
            current_lines.append(item.content)
            current_tokens += item_tokens

    flush()
    return chunks
