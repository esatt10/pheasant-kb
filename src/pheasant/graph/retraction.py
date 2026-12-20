from __future__ import annotations

from typing import Any

from pheasant.extensions import extension_provenance_types
from pheasant.graph.enrichment import ArtifactEnrichment

TEXT_DERIVED_EDGE_TYPES = frozenset({"imports", "calls", "mentions"})
SHARED_ENRICHMENT_NODE_TYPES = frozenset({"external_reference", "symbol", "entity"})

RESOLUTION_PASSES = frozenset(
    {"internal_resolution", "cross_source_resolution", "image_resolution"}
)


def retract_resolutions(graph: Any, previous: set[tuple], resolved: list) -> None:
    previous.difference_update((edge.source, edge.target, edge.type) for edge in resolved)
    if previous and getattr(graph, "is_row_working_set", False):
        graph.prefetch_pairs((a, b) for a, b, _ in previous)
    for source, target, kind in sorted(previous):
        graph.remove_edges_where(
            source,
            target,
            lambda attrs, kind=kind: (
                attrs.get("type") == kind and attrs.get("enrichment_pass") in RESOLUTION_PASSES
            ),
        )


def drop_stale_chunks(graph: Any, artifact_id: str, current: set[str]) -> int:
    if artifact_id not in graph:
        return 0
    stale = [
        target
        for _, target, edge_map in graph.out_edges(artifact_id)
        if target not in current
        and edge_map
        and all(data.get("type") == "has_chunk" for data in edge_map.values())
    ]
    if stale:
        graph.remove_nodes_from(stale)
    return len(stale)


def drop_embeds(graph: Any, artifact_id: str) -> None:
    if artifact_id not in graph:
        return
    pairs = [
        (source, target)
        for source, target, edge_map in graph.out_edges(artifact_id)
        if edge_map and all(data.get("type") == "embeds" for data in edge_map.values())
    ]
    if pairs:
        graph.remove_edges_from(pairs)


def retract_stale_enrichment(
    graph: Any, artifact_id: str, enrichment: ArtifactEnrichment
) -> set[str]:
    if artifact_id not in graph:
        return set()
    derived = TEXT_DERIVED_EDGE_TYPES
    keep = {
        (edge.target, edge.type)
        for edge in enrichment.edges
        if edge.source == artifact_id and edge.type in derived
    }
    stub_ids = {target for target, edge_type in keep if edge_type == "imports"}
    imports_made = {
        (node.attrs.get("reference"), node.attrs.get("reference_type"))
        for node in enrichment.nodes
        if node.id in stub_ids
    }

    def stale(target: str, attrs: dict[str, Any]) -> bool:
        edge_type = attrs.get("type")
        if edge_type not in derived or (target, edge_type) in keep:
            return False
        if edge_type == "imports" and "reference" in attrs:
            return (attrs.get("reference"), attrs.get("reference_type")) not in imports_made
        return True

    detached: list[str] = []
    for _, target, edge_map in graph.out_edges(artifact_id):
        if any(stale(target, attrs) for attrs in edge_map.values()):
            graph.remove_edges_where(
                artifact_id, target, lambda attrs, target=target: stale(target, attrs)
            )
            detached.append(target)
    if not detached:
        return set()
    current_symbols = {node.id for node in enrichment.nodes if node.type == "symbol"}
    nodes = graph.node_map()
    owned: list[str] = []
    shared: set[str] = set()
    for target in detached:
        attrs = nodes.get(target) or {}
        if attrs.get("type") == "symbol" and attrs.get("artifact_id") == artifact_id:
            if target not in current_symbols:
                owned.append(target)
        elif attrs.get("type") in SHARED_ENRICHMENT_NODE_TYPES:
            shared.add(target)
    if owned:
        graph.remove_nodes_from(owned)
    return shared


_OWNED_BY_ARTIFACT = frozenset({"chunk", "heading"})


def remove_vanished_artifacts(
    graph: Any, source_name: str, vanished: list[tuple[str, str, str | None]]
) -> set[str]:
    remove: set[str] = set()
    shared: set[str] = set()
    directories: set[str] = set()
    nodes = graph.node_map()
    for artifact_id, relative_path, branch in vanished:
        if artifact_id not in graph:
            continue
        remove.add(artifact_id)
        for _, target, _edges in graph.out_edges(artifact_id):
            attrs = nodes.get(target) or {}
            kind = attrs.get("type")
            if kind in _OWNED_BY_ARTIFACT or (
                attrs.get("artifact_id") == artifact_id
                and (kind == "symbol" or kind in extension_provenance_types())
            ):
                remove.add(target)
            elif kind in SHARED_ENRICHMENT_NODE_TYPES:
                shared.add(target)
        parts = [part for part in relative_path.replace("\\", "/").split("/")[:-1] if part]
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            directories.add(f"directory:{source_name}:{prefix}:branch={branch or 'none'}")
    for directory in sorted(directories, key=lambda d: d.count("/"), reverse=True):
        if directory not in graph:
            continue
        children = {target for _, target, _ in graph.out_edges(directory)}
        if children <= remove:
            remove.add(directory)
    if remove:
        graph.remove_nodes_from(remove)
    return shared - remove
