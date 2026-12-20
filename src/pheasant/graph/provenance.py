from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Sequence
from typing import Any

NEXT_CHUNK = "next_chunk"
SECTION_HAS_CHUNK = "section_has_chunk"
NEXT_HEADING = "next_heading"

PROVENANCE_EDGE_TYPES = frozenset({NEXT_CHUNK, SECTION_HAS_CHUNK, NEXT_HEADING})

REFERS_TO = "refers_to"
UNRANKED_EDGE_TYPES = PROVENANCE_EDGE_TYPES | {REFERS_TO}

PROVENANCE_ATTRIBUTES = frozenset({"chunk_index", "order", "page", "page_start", "page_end"})


def page_starts(page_lines: Sequence[int | None] | None) -> tuple[list[int], list[int]]:
    lines: list[int] = []
    numbers: list[int] = []
    for number, line in enumerate(page_lines or (), start=1):
        if line is None:
            continue
        if lines and line < lines[-1]:
            return [], []
        lines.append(int(line))
        numbers.append(number)
    return lines, numbers


def page_of(starts: tuple[list[int], list[int]], line: int | None) -> int | None:
    lines, numbers = starts
    if not lines or line is None:
        return None
    position = bisect_right(lines, int(line)) - 1
    return numbers[max(position, 0)]


def chunk_pages(
    starts: tuple[list[int], list[int]], start_line: int, end_line: int
) -> tuple[int | None, int | None]:
    first = page_of(starts, start_line)
    if first is None:
        return None, None
    last = page_of(starts, max(start_line, end_line))
    return first, max(first, last or first)


def section_chunks(
    headings: Sequence[tuple[str, int]],
    chunks: Sequence[tuple[str, int, int]],
) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    ordered = sorted(chunks, key=lambda chunk: (chunk[1], chunk[2]))
    starts = [chunk[1] for chunk in ordered]
    for position, (heading_id, line) in enumerate(headings):
        end = headings[position + 1][1] - 1 if position + 1 < len(headings) else None
        if end is not None and end < line:
            end = line
        targets = found.setdefault(heading_id, [])
        stop = len(ordered) if end is None else bisect_right(starts, end)
        span: list[str] = []
        for chunk_id, _start, finish in reversed(ordered[:stop]):
            if finish < line:
                break
            span.append(chunk_id)
        for chunk_id in reversed(span):
            if chunk_id not in targets:
                targets.append(chunk_id)
    return found


def retract_unwanted(
    graph: Any,
    sources: Iterable[str],
    edge_type: str,
    wanted: dict[str, set[str]],
) -> int:
    sources = [node for node in dict.fromkeys(sources) if node in graph]
    if not sources:
        return 0
    batch = getattr(graph, "out_edges_batch", None)
    adjacency = (
        batch(sources)
        if callable(batch)
        else {node: list(graph.out_edges(node)) for node in sources}
    )
    removed = 0
    for source in sources:
        keep = wanted.get(source, set())
        for _src, target, edge_map in adjacency.get(source, ()):
            if target in keep:
                continue
            if any(data.get("type") == edge_type for data in edge_map.values()):
                removed += graph.remove_edges_where(
                    source, target, lambda attrs: attrs.get("type") == edge_type
                )
    return removed
