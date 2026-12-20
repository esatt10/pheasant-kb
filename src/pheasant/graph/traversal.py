from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import Any

from pheasant.graph.simple import SimpleMultiDiGraph

HIERARCHY_EDGE_TYPES = ("contains",)

MAX_DEPTH = 10

NEIGHBORS_MANY_PARALLELISM = 4


def neighbors_many(
    graph: Any, node_ids: Sequence[str], depth: int = 1, max_nodes: int | None = None
) -> list[dict[str, Any]]:
    roots = [str(node_id) for node_id in node_ids]
    if len(roots) <= 1:
        return [neighbors(graph, root, depth, max_nodes=max_nodes) for root in roots]
    contexts = [copy_context() for _ in roots]
    with ThreadPoolExecutor(
        max_workers=min(len(roots), NEIGHBORS_MANY_PARALLELISM),
        thread_name_prefix="pheasant-graph-walk",
    ) as pool:
        futures = [
            pool.submit(context.run, neighbors, graph, root, depth, None, max_nodes)
            for context, root in zip(contexts, roots, strict=True)
        ]
        return [future.result() for future in futures]


def _hierarchy_first(out_edges: list) -> list:
    def rank(entry) -> int:
        types = {data.get("type") for data in entry[2].values()}
        return 0 if types & set(HIERARCHY_EDGE_TYPES) else 1

    return sorted(out_edges, key=rank)


def neighbors(
    graph: SimpleMultiDiGraph,
    node_id: str,
    depth: int = 1,
    edge_types: list[str] | None = None,
    max_nodes: int | None = None,
    exclude_edge_types: set[str] | None = None,
    exclude_node_types: set[str] | None = None,
) -> dict[str, Any]:
    remote = getattr(graph, "remote_neighbors", None)
    if callable(remote):
        return remote(
            node_id=node_id,
            depth=depth,
            edge_types=edge_types,
            max_nodes=max_nodes,
            exclude_edge_types=sorted(exclude_edge_types) if exclude_edge_types else None,
            exclude_node_types=sorted(exclude_node_types) if exclude_node_types else None,
        )
    if node_id not in graph:
        return {"node_id": node_id, "depth": depth, "neighbors": []}
    max_depth = max(1, min(int(depth or 1), MAX_DEPTH))
    allowed = set(edge_types or [])
    frontier: deque = deque([(node_id, 0, [node_id])])
    visited = {node_id}
    found: list[dict] = []
    while frontier:
        if max_nodes is not None and len(found) >= max_nodes:
            break
        current_depth = frontier[0][1]
        if current_depth >= max_depth:
            break
        level = list(frontier)
        frontier = deque()
        start = 0
        while start < len(level):
            if max_nodes is not None and len(found) >= max_nodes:
                break
            remaining = None if max_nodes is None else max_nodes - len(found)
            limit = _frontier_budget(
                remaining, len(visited), allowed, exclude_edge_types, exclude_node_types
            )
            part = level[start : start + _frontier_block(len(level), limit)]
            start += len(part)
            adjacency = _out_edges_for(
                graph,
                [current for current, _d, _p in part],
                priority_types=HIERARCHY_EDGE_TYPES,
                limit_per_source=limit,
            )
            reachable = [
                target
                for entries in adjacency.values()
                for _source, target, _edge_map in entries
                if target not in visited
            ]
            attributes = _nodes_for(graph, reachable, budget=remaining)
            _expand_part(
                part,
                adjacency,
                attributes,
                allowed,
                exclude_edge_types,
                exclude_node_types,
                visited,
                found,
                frontier,
                max_nodes,
            )
    return {"node_id": node_id, "depth": depth, "neighbors": found}


FRONTIER_PAIRS_PER_FETCH = 2048


def _frontier_block(level_size: int, limit: int | None) -> int:
    if limit is None:
        return max(1, level_size)
    return max(1, FRONTIER_PAIRS_PER_FETCH // max(1, int(limit)))


def _expand_part(
    part: list,
    adjacency: dict,
    attributes: Any,
    allowed: set[str],
    exclude_edge_types: set[str] | None,
    exclude_node_types: set[str] | None,
    visited: set[str],
    found: list[dict],
    frontier: deque,
    max_nodes: int | None,
) -> None:
    for current, current_depth, path in part:
        if max_nodes is not None and len(found) >= max_nodes:
            break
        for _source, target, edge_map in adjacency.get(current, []):
            matching = [
                data
                for data in edge_map.values()
                if (not allowed or data.get("type") in allowed)
                and not (exclude_edge_types and data.get("type") in exclude_edge_types)
            ]
            if not matching:
                continue
            if exclude_node_types:
                target_type = (attributes.get(target) or {}).get("type")
                if target_type in exclude_node_types:
                    continue
            next_depth = current_depth + 1
            if target in visited:
                continue
            visited.add(target)
            edge_type_values = sorted({data.get("type") for data in matching if data.get("type")})
            found.append(
                {
                    "node_id": target,
                    "depth": next_depth,
                    "edge_types": edge_type_values,
                    "path": [*path, target],
                    "node": dict(attributes.get(target) or {}),
                }
            )
            frontier.append((target, next_depth, [*path, target]))
            if max_nodes is not None and len(found) >= max_nodes:
                break


def _frontier_budget(
    max_nodes: int | None,
    visited: int,
    allowed: set[str],
    exclude_edge_types: set[str] | None,
    exclude_node_types: set[str] | None,
) -> int | None:
    if max_nodes is None or allowed or exclude_edge_types or exclude_node_types:
        return None
    return int(max_nodes) + int(visited)


def _out_edges_for(
    graph: Any,
    node_ids: list[str],
    targets: list[str] | None = None,
    priority_types: Sequence[str] = (),
    limit_per_source: int | None = None,
) -> dict[str, list]:
    batch = getattr(graph, "out_edges_batch", None)
    if callable(batch):
        if limit_per_source is not None:
            return batch(node_ids, targets, priority_types, limit_per_source, keys_only=True)
        return batch(node_ids, targets, priority_types, limit_per_source)
    edges = {node_id: graph.out_edges(node_id) for node_id in node_ids}
    if targets is not None:
        keep = set(targets)
        edges = {
            node_id: [entry for entry in entries if entry[1] in keep]
            for node_id, entries in edges.items()
        }
    if priority_types:
        edges = {node_id: _hierarchy_first(entries) for node_id, entries in edges.items()}
    return edges


PREFETCH_BLOCK = 256


class _BatchedNodes:
    def __init__(self, fetch: Any, candidates: list[str], block: int) -> None:
        self._fetch = fetch
        self._candidates = candidates
        self._at = 0
        self._block = max(1, block)
        self._known: dict[str, dict | None] = {}

    def get(self, key: str, default: Any = None) -> Any:
        if key not in self._known:
            self._fill(key)
        found = self._known.get(key)
        return default if found is None else found

    def _fill(self, key: str) -> None:
        batch: list[str] = []
        while self._at < len(self._candidates) and len(batch) < self._block:
            candidate = self._candidates[self._at]
            self._at += 1
            if candidate not in self._known:
                batch.append(candidate)
        if key not in batch and key not in self._known:
            batch.append(key)
        found = self._fetch(batch) if batch else {}
        for node_id in batch:
            self._known[node_id] = found.get(node_id)


def _nodes_for(graph: Any, node_ids: list[str], budget: int | None = None) -> Any:
    batch = getattr(graph, "prefetch_nodes", None)
    if not callable(batch):
        return {node_id: (graph.nodes.get(node_id) or {}) for node_id in node_ids}
    block = PREFETCH_BLOCK if budget is None else max(1, min(int(budget), PREFETCH_BLOCK))
    if len(node_ids) <= block:
        return batch(node_ids)
    return _BatchedNodes(batch, node_ids, block)


def slice_(
    graph: SimpleMultiDiGraph,
    node_id: str,
    depth: int = 1,
    edge_types: list[str] | None = None,
    limit: int = 100,
    exclude_edge_types: set[str] | None = None,
    exclude_node_types: set[str] | None = None,
) -> dict[str, Any]:
    remote = getattr(graph, "remote_slice", None)
    if callable(remote):
        return remote(
            node_id=node_id,
            depth=depth,
            edge_types=edge_types,
            limit=limit,
            exclude_edge_types=sorted(exclude_edge_types) if exclude_edge_types else None,
            exclude_node_types=sorted(exclude_node_types) if exclude_node_types else None,
        )
    neighbour_limit = max(0, int(limit))
    traversal = neighbors(
        graph,
        node_id,
        depth,
        edge_types,
        max_nodes=neighbour_limit + 1,
        exclude_edge_types=exclude_edge_types,
        exclude_node_types=exclude_node_types,
    )
    all_neighbors = traversal["neighbors"]
    kept = all_neighbors[:neighbour_limit]
    node_ids = [node_id] + [item["node_id"] for item in kept]
    node_set = set(node_ids)
    depths: dict[str, int] = {node_id: 0}
    for item in kept:
        target = str(item["node_id"])
        hop = int(item.get("depth") or 0)
        if hop < depths.get(target, hop + 1):
            depths[target] = hop
    links = []
    allowed = set(edge_types or [])
    inside = sorted(node_set)
    adjacency = _out_edges_for(graph, inside, inside)
    attributes = _nodes_for(graph, node_ids)
    for source in node_set:
        for _src, target, edge_map in adjacency.get(source, []):
            if target not in node_set:
                continue
            for key, data in edge_map.items():
                if allowed and data.get("type") not in allowed:
                    continue
                links.append({"source": source, "target": target, "key": key, **data})
    return {
        "node_id": node_id,
        "depth": depth,
        "nodes": [dict(attrs) for attrs in (attributes.get(item) for item in node_ids) if attrs],
        "links": links,
        "depths": depths,
        "truncated": len(all_neighbors) > neighbour_limit,
    }


EXPANSION_FIELDS = ("type", "label", "source_id", "relative_path", "artifact_id")

EXPANSION_SUMMARY_CHARS = 240


def expand(
    graph: SimpleMultiDiGraph,
    seeds: Sequence[str],
    *,
    depth: int = 1,
    edge_types: list[str] | None = None,
    exclude_edge_types: set[str] | None = None,
    max_neighbors: int = 8,
    fetch: int | None = None,
    admit: Any = None,
) -> dict[str, dict[str, Any]]:
    budget = max(int(max_neighbors), int(fetch or 0))
    expanded: dict[str, dict[str, Any]] = {}
    for seed in seeds:
        if seed in expanded:
            continue
        walk = neighbors(
            graph,
            seed,
            depth,
            edge_types,
            max_nodes=budget + 1,
            exclude_edge_types=exclude_edge_types,
        )
        found = list(walk.get("neighbors") or [])
        collected = len(found)
        if callable(admit) and found:
            allowed = admit(found)
            hidden = {str(item["node_id"]) for item in found} - {
                str(item["node_id"]) for item in allowed
            }
            found = [
                item
                for item in allowed
                if not hidden.intersection(str(step) for step in (item.get("path") or [])[1:-1])
            ]
        kept = found[: int(max_neighbors)]
        expanded[seed] = {
            "neighbors": [_compact_neighbor(item) for item in kept],
            "truncated": collected > budget or len(found) > len(kept),
        }
    return expanded


def _compact_neighbor(item: dict[str, Any]) -> dict[str, Any]:
    node = item.get("node") or {}
    path = item.get("path") or []
    compact: dict[str, Any] = {
        "node_id": item["node_id"],
        "depth": item.get("depth"),
        "edge_types": item.get("edge_types") or [],
        "via": path[-2] if len(path) >= 2 else None,
    }
    for field in EXPANSION_FIELDS:
        value = node.get(field)
        if value not in (None, ""):
            compact[field] = value
    summary = node.get("summary")
    if summary:
        compact["summary"] = str(summary)[:EXPANSION_SUMMARY_CHARS]
    return compact
