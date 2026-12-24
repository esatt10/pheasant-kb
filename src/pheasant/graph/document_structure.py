from __future__ import annotations

import hashlib
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

from pheasant.graph.provenance import (
    NEXT_HEADING,
    SECTION_HAS_CHUNK,
    page_of,
    page_starts,
    retract_unwanted,
    section_chunks,
)

if TYPE_CHECKING:
    from pheasant.config.schema import SourceConfig
    from pheasant.ingestion.pipeline import ParsedArtifact


STEP = 1_000


def chunk_node_id(source_name: str, relative_path: str, chunk: Any) -> str:
    return f"chunk:{source_name}:{relative_path}:sha256={chunk.text_hash}:chunk={chunk.index:04d}"


def heading_node_id(source_name: str, relative_path: str, path: str) -> str:
    digest = hashlib.sha256(path.encode("utf-8")).hexdigest()[:16]
    return f"heading:{source_name}:{relative_path}:sha256={digest}"


def prefetch(
    builder: Any,
    source: SourceConfig,
    artifact: ParsedArtifact,
    chunk_ids: list[str],
    known: bool = True,
) -> Generator[None, None, None]:
    prefetch_pairs = getattr(builder.graph, "prefetch_pairs", None)
    prefetch_nodes = getattr(builder.graph, "prefetch_nodes", None)
    if not callable(prefetch_pairs) or not callable(prefetch_nodes):
        return
    headings = getattr(artifact, "headings", None) or ()
    placed = [
        (heading_node_id(source.name, artifact.relative_path, heading.path), heading.line)
        for heading in headings
    ]
    heading_ids = list(dict.fromkeys(heading_id for heading_id, _line in placed))
    owned = [*chunk_ids, *heading_ids]
    if not known:
        builder.graph.assume_new([*owned, artifact.id])
        return
    prefetch_nodes([artifact.id])
    for start in range(0, len(owned), STEP):
        if start:
            yield
        prefetch_nodes(owned[start : start + STEP])
    pairs = [(artifact.id, chunk_id) for chunk_id in chunk_ids]
    pairs += list(zip(chunk_ids, chunk_ids[1:], strict=False))
    pairs += [(artifact.id, heading_id) for heading_id in heading_ids]
    pairs += list(zip(heading_ids, heading_ids[1:], strict=False))
    spans = [
        (chunk_id, chunk.start_line, chunk.end_line)
        for chunk_id, chunk in zip(chunk_ids, artifact.chunks, strict=True)
    ]
    for heading_id, targets in section_chunks(placed, spans).items():
        pairs += [(heading_id, chunk_id) for chunk_id in targets]
    for start in range(0, len(pairs), STEP):
        if start:
            yield
        prefetch_pairs(pairs[start : start + STEP])


def _directories(source: SourceConfig, artifact: ParsedArtifact) -> list[str]:
    parts = [part for part in artifact.relative_path.replace("\\", "/").split("/")[:-1] if part]
    branch = artifact.git_branch or "none"
    return [
        f"directory:{source.name}:{'/'.join(parts[:depth])}:branch={branch}"
        for depth in range(1, len(parts) + 1)
    ]


def prefetch_documents(
    builder: Any, source: SourceConfig, artifacts: list[ParsedArtifact], enrichments: list[Any]
) -> None:
    graph = builder.graph
    if not getattr(graph, "is_row_working_set", False):
        return
    root = f"source:{builder.kb_id}:{source.name}"
    nodes: set[str] = set()
    pairs: set[tuple[str, str]] = set()
    for artifact, enrichment in zip(artifacts, enrichments, strict=True):
        chain = [root, *_directories(source, artifact), artifact.id]
        nodes.update(chain)
        nodes.update(node.id for node in enrichment.nodes)
        pairs.update(zip(chain, chain[1:], strict=False))
        pairs.add((root, artifact.id))
        pairs.update((edge.source, edge.target) for edge in enrichment.edges)
    graph.prefetch_nodes(sorted(nodes))
    graph.assume_absent_edges(nodes)
    known = [artifact.id for artifact in artifacts if graph.has_node(artifact.id)]
    if known:
        graph.out_edges_batch(known)
    graph.prefetch_pairs(pairs)


def heading_steps(
    builder: Any,
    source: SourceConfig,
    artifact: ParsedArtifact,
    chunk_ids: list[str] | None = None,
) -> Generator[None, None, int]:
    headings = getattr(artifact, "headings", None) or []
    if not getattr(getattr(source, "taxonomy", None), "graph_nodes", True):
        headings = []
    current = {
        heading_node_id(source.name, artifact.relative_path, heading.path) for heading in headings
    }
    if artifact.id in builder.graph:
        stale = [
            target
            for _, target, edge_map in builder.graph.out_edges(artifact.id)
            if target not in current
            and any(data.get("type") == "has_heading" for data in edge_map.values())
        ]
        if stale:
            builder.graph.remove_nodes_from(stale)
    if not headings:
        return 0
    pages = page_starts(getattr(artifact, "page_lines", None))
    order: dict[str, int] = {}
    placed: list[tuple[str, int]] = []

    stack: list[tuple[int, str]] = []
    emitted = 0
    for heading in headings:
        if emitted and emitted % STEP == 0:
            yield
        heading_id = heading_node_id(source.name, artifact.relative_path, heading.path)
        placed.append((heading_id, heading.line))
        first = heading_id not in order
        order.setdefault(heading_id, len(order))
        page = page_of(pages, heading.line)
        builder.upsert_node(
            heading_id,
            "heading",
            heading.label,
            {
                "source_id": source.name,
                "artifact_id": artifact.id,
                "level": heading.level,
                "pattern_level": heading.pattern_level,
                "number": heading.number,
                "title": heading.title,
                "kind": heading.kind,
                "heading_path": heading.path,
                "start_line": heading.line,
                "order": order[heading_id],
                **({"page": page} if page is not None and first else {}),
                "relative_path": artifact.relative_path,
                "ordinal_parts": list(heading.ordinal.parts) if heading.ordinal else [],
                "ordinal_series": heading.ordinal.series if heading.ordinal else None,
                "ordinal_suffix": heading.ordinal.suffix if heading.ordinal else "",
                "ordinal_relative": bool(heading.ordinal.relative) if heading.ordinal else False,
            },
        )
        while stack and stack[-1][0] >= heading.level:
            stack.pop()
        parent = stack[-1][1] if stack else None
        if parent is None:
            builder.upsert_edge(artifact.id, heading_id, "has_heading", {"source_id": source.name})
        else:
            builder.upsert_edge(parent, heading_id, "contains", {"source_id": source.name})
            builder.upsert_edge(artifact.id, heading_id, "has_heading", {"source_id": source.name})
        stack.append((heading.level, heading_id))
        emitted += 1
    yield from _link_sections(builder, source, artifact, list(order), placed, chunk_ids)
    return emitted


def _link_sections(
    builder: Any,
    source: SourceConfig,
    artifact: ParsedArtifact,
    ordered: list[str],
    placed: list[tuple[str, int]],
    chunk_ids: list[str] | None,
) -> Generator[None, None, None]:
    attrs = {"source_id": source.name}
    wanted_next = {
        current: {following} for current, following in zip(ordered, ordered[1:], strict=False)
    }
    if chunk_ids is None:
        chunk_ids = [
            chunk_node_id(source.name, artifact.relative_path, chunk) for chunk in artifact.chunks
        ]
    spans = [
        (chunk_id, chunk.start_line, chunk.end_line)
        for chunk_id, chunk in zip(chunk_ids, artifact.chunks, strict=True)
    ]
    sections = section_chunks(placed, spans)
    wanted_chunks = {heading_id: set(targets) for heading_id, targets in sections.items()}
    retract_unwanted(builder.graph, ordered, NEXT_HEADING, wanted_next)
    retract_unwanted(builder.graph, ordered, SECTION_HAS_CHUNK, wanted_chunks)
    edges = [(a, b, NEXT_HEADING) for a, b in zip(ordered, ordered[1:], strict=False)]
    edges += [(h, chunk, SECTION_HAS_CHUNK) for h in ordered for chunk in sections.get(h, ())]
    for position, (origin, target, edge_type) in enumerate(edges, start=1):
        if position % STEP == 0:
            yield
        builder.upsert_edge(origin, target, edge_type, dict(attrs))
