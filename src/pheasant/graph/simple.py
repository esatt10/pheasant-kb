from __future__ import annotations

import contextvars
import json
import threading
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from pheasant.graph.provenance import PROVENANCE_ATTRIBUTES

UNSEARCHED_NODE_TYPES = frozenset({"canonical_entity"})


def _search_blob(attrs: dict[str, Any]) -> str:
    if attrs.get("type") in UNSEARCHED_NODE_TYPES:
        return ""
    parts = []
    for key, value in attrs.items():
        if value is None or isinstance(value, bool) or key in PROVENANCE_ATTRIBUTES:
            continue
        if isinstance(value, (str, int, float)):
            parts.append(str(value))
        elif isinstance(value, (list, tuple, set)):
            parts.extend(str(item) for item in value)
        elif isinstance(value, dict):
            parts.extend(str(item) for item in value.values())
    return " ".join(parts).lower()


WRITING_SOURCE: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "pheasant_graph_writing_source", default=None
)


@contextmanager
def writing_source(name: str | None) -> Iterator[None]:
    token = WRITING_SOURCE.set(name)
    try:
        yield
    finally:
        WRITING_SOURCE.reset(token)


class NodeView:
    def __init__(self, graph):
        self.graph = graph

    def __getitem__(self, key):
        with self.graph._lock:
            return self.graph._nodes[key]

    def __iter__(self):
        with self.graph._lock:
            return iter(tuple(self.graph._nodes))

    def __contains__(self, key):
        return key in self.graph._nodes

    def __call__(self, data: bool = False):
        with self.graph._lock:
            return list(self.graph._nodes.items()) if data else list(self.graph._nodes)

    def get(self, key, default=None):
        with self.graph._lock:
            return self.graph._nodes.get(key, default)


class SimpleMultiDiGraph:
    def __init__(self):
        self._nodes: dict[str, dict[str, Any]] = {}
        self._edges: dict[tuple[str, str], dict[int, dict[str, Any]]] = defaultdict(dict)
        self._out: dict[str, dict[str, None]] = {}
        self._in: dict[str, dict[str, None]] = {}
        self._lock = threading.RLock()
        self._edge_count = 0
        self._type_counts: dict[str, int] = {}
        self._search_blobs: dict[str, str] = {}
        self._dirty_nodes: set[str] = set()
        self._removed_nodes: set[str] = set()
        self._pending_nodes: set[str] = set()
        self._pending_removed_nodes: set[str] = set()
        self._pending_pairs: set[tuple[str, str]] = set()
        self._pending_removed_pairs: set[tuple[str, str]] = set()
        self._owner: dict[Any, str | None] = {}
        self.nodes = NodeView(self)

    def reading(self):
        return self._lock

    def __contains__(self, node):
        return node in self._nodes

    def __len__(self):
        return len(self._nodes)

    def has_node(self, node):
        return node in self._nodes

    def add_node(self, node, **attrs):
        with self._lock:
            existing = self._nodes.get(node)
            merged = {**(existing or {}), **attrs}
            self._nodes[node] = merged
            self._retype(existing.get("type") if existing else None, merged.get("type"))
            self._search_blobs[node] = _search_blob(merged)
            self._dirty_nodes.add(node)
            self._removed_nodes.discard(node)
            self._pending_nodes.add(node)
            self._owner[node] = WRITING_SOURCE.get()

    def add_edge(self, source, target, **attrs):
        with self._lock:
            data = self._edges[(source, target)]
            data[max(data, default=-1) + 1] = attrs
            self._edge_count += 1
            self._link(source, target)
            self._pending_pairs.add((source, target))
            self._pending_removed_pairs.discard((source, target))
            self._owner[(source, target)] = WRITING_SOURCE.get()

    def touch_edge(self, source, target):
        with self._lock:
            if (source, target) in self._edges:
                self._pending_pairs.add((source, target))
                self._pending_removed_pairs.discard((source, target))
                self._owner[(source, target)] = WRITING_SOURCE.get()

    def _retype(self, old: Any, new: Any) -> None:
        if old == new:
            return
        if old is not None:
            remaining = self._type_counts.get(str(old), 0) - 1
            if remaining > 0:
                self._type_counts[str(old)] = remaining
            else:
                self._type_counts.pop(str(old), None)
        if new is not None:
            self._type_counts[str(new)] = self._type_counts.get(str(new), 0) + 1

    def remove_nodes_from(self, nodes):
        remove = set(nodes)
        with self._lock:
            for node in remove:
                existing = self._nodes.pop(node, None)
                if existing is not None:
                    self._retype(existing.get("type"), None)
                self._search_blobs.pop(node, None)
                self._dirty_nodes.discard(node)
                self._pending_nodes.discard(node)
                if existing is not None:
                    self._removed_nodes.add(node)
                    self._pending_removed_nodes.add(node)
                    self._owner[node] = WRITING_SOURCE.get()
            for edge in self._incident(remove):
                dropped = self._edges.pop(edge, None)
                self._edge_count -= len(dropped or ())
                self._drop_adjacency(*edge)
                self._pending_pairs.discard(edge)

    def remove_edges_from(self, edges):
        with self._lock:
            for source, target in edges:
                dropped = self._edges.pop((source, target), None)
                self._edge_count -= len(dropped or ())
                self._drop_adjacency(source, target)
                self._pending_pairs.discard((source, target))
                if dropped:
                    self._pending_removed_pairs.add((source, target))
                    self._owner[(source, target)] = WRITING_SOURCE.get()

    def remove_edges_where(self, source, target, predicate) -> int:
        with self._lock:
            data = self._edges.get((source, target))
            if not data:
                return 0
            kept = [attrs for attrs in data.values() if not predicate(attrs)]
            removed = len(data) - len(kept)
            if not removed:
                return 0
            self._edge_count -= removed
            self._owner[(source, target)] = WRITING_SOURCE.get()
            if kept:
                self._edges[(source, target)] = dict(enumerate(kept))
                self._pending_pairs.add((source, target))
                self._pending_removed_pairs.discard((source, target))
            else:
                self._edges.pop((source, target), None)
                self._drop_adjacency(source, target)
                self._pending_pairs.discard((source, target))
                self._pending_removed_pairs.add((source, target))
            return removed

    def _link(self, source: str, target: str) -> None:
        self._out.setdefault(source, {})[target] = None
        self._in.setdefault(target, {})[source] = None

    def _incident(self, nodes: Any) -> set[tuple[str, str]]:
        pairs = {(node, target) for node in nodes for target in self._out.get(node, ())}
        pairs.update((source, node) for node in nodes for source in self._in.get(node, ()))
        return pairs

    def _drop_adjacency(self, source: str, target: str) -> None:
        for held, node, other in ((self._out, source, target), (self._in, target, source)):
            linked = held.get(node)
            if linked is None:
                continue
            linked.pop(other, None)
            if not linked:
                held.pop(node, None)

    def get_edge_data(self, source, target, default=None):
        with self._lock:
            found = self._edges.get((source, target))
            return default if found is None else found

    def edges(self):
        with self._lock:
            return [
                (endpoints, {key: dict(data) for key, data in edge_map.items()})
                for endpoints, edge_map in self._edges.items()
            ]

    def neighbors(self, node):
        with self._lock:
            return list(self._out.get(node, ()))

    def out_edges(self, node):
        with self._lock:
            edges = []
            for target in self._out.get(node, ()):
                edge_map = self._edges.get((node, target))
                if not edge_map:
                    continue
                edges.append((node, target, {key: dict(data) for key, data in edge_map.items()}))
            return edges

    def out_edges_batch(
        self, node_ids, targets=None, priority_types=(), limit_per_source=None, keys_only=False
    ):
        keep = None if targets is None else set(targets)
        with self._lock:
            edges = {node_id: self.out_edges(node_id) for node_id in node_ids}
        if keep is not None:
            edges = {
                node_id: [entry for entry in entries if entry[1] in keep]
                for node_id, entries in edges.items()
            }
        if priority_types:
            wanted = set(priority_types)
            for node_id, entries in edges.items():
                edges[node_id] = sorted(
                    entries,
                    key=lambda entry: (
                        0 if {data.get("type") for data in entry[2].values()} & wanted else 1
                    ),
                )
        if limit_per_source is not None:
            cut = max(0, int(limit_per_source))
            edges = {node_id: entries[:cut] for node_id, entries in edges.items()}
        return edges

    def in_edges_batch(self, node_ids):
        wanted = set(node_ids)
        found: dict[str, list] = {}
        with self._lock:
            for (source, target), edge_map in self._edges.items():
                if target in wanted and edge_map:
                    found.setdefault(target, []).append(
                        (source, target, {key: dict(data) for key, data in edge_map.items()})
                    )
        return found

    def prefetch_nodes(self, node_ids, materialized=False):
        with self._lock:
            return {
                node_id: dict(self._nodes[node_id])
                for node_id in node_ids
                if node_id in self._nodes
            }

    def number_of_nodes(self):
        return len(self._nodes)

    def number_of_edges(self):
        return self._edge_count

    def type_counts(self) -> dict[str, int]:
        with self._lock:
            return dict(self._type_counts)

    def iter_nodes(self):
        return self._nodes.items()

    def search_blobs(self):
        return self._search_blobs

    def index_rows(self) -> list[tuple[str, str, str]]:
        with self._lock:
            return [
                (node_id, str(attrs.get("source_id") or ""), self._search_blobs.get(node_id, ""))
                for node_id, attrs in self._nodes.items()
            ]

    def index_rows_for(self, node_ids: list[str]) -> list[tuple[str, str, str]]:
        with self._lock:
            return [
                (
                    node_id,
                    str(self._nodes[node_id].get("source_id") or ""),
                    self._search_blobs.get(node_id, ""),
                )
                for node_id in node_ids
                if node_id in self._nodes
            ]

    def _mine(self, key: Any, source: str | None) -> bool:
        return source is None or self._owner.get(key) in (source, None)

    def _held(self, held: set, source: str | None, only: set | None) -> list:
        return [key for key in (held if only is None else held & only) if self._mine(key, source)]

    def pending_keys(self, source: str | None = None) -> list[Any]:
        with self._lock:
            keys: list[Any] = sorted(self._held(self._pending_removed_nodes, source, None))
            keys += sorted(
                self._held(self._pending_nodes, source, None),
                key=lambda node: ("artifact_id" in (self._nodes.get(node) or {}), node),
            )
            pairs = self._pending_pairs | self._pending_removed_pairs
            return keys + sorted(self._held(pairs, source, None))

    def index_pending_keys(self, source: str | None = None) -> list[str]:
        with self._lock:
            return sorted(self._held(self._removed_nodes | self._dirty_nodes, source, None))

    def take_index_delta(
        self,
        source: str | None = None,
        limit: int | None = None,
        only: set[str] | None = None,
    ) -> tuple[list[tuple[str, str, str]], list[str]]:
        with self._lock:
            dirty = self._held(self._dirty_nodes, source, only)
            removed = self._held(self._removed_nodes, source, only)
            if limit is not None:
                removed = sorted(removed)[:limit]
                dirty = sorted(dirty)[: max(0, limit - len(removed))]
            upserts = [
                (
                    node_id,
                    str((self._nodes.get(node_id) or {}).get("source_id") or ""),
                    self._search_blobs.get(node_id, ""),
                )
                for node_id in dirty
                if node_id in self._nodes
            ]
            self._dirty_nodes.difference_update(dirty)
            self._removed_nodes.difference_update(removed)
            self._forget_owners(dirty + removed)
            return upserts, list(removed)

    def graph_delta(
        self,
        source: str | None = None,
        limit: int | None = None,
        only: set[Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            removed = sorted(self._held(self._pending_removed_nodes, source, only))
            node_ids = self._held(self._pending_nodes, source, only)
            pairs = set(self._held(self._pending_pairs, source, only))
            removed_pairs = set(self._held(self._pending_removed_pairs, source, only))
            if limit is not None:
                removed = removed[:limit]
                node_ids = sorted(node_ids)[: max(0, limit - len(removed))]
                room = max(0, limit - len(removed) - len(node_ids))
                pairs = set(sorted(pairs)[:room])
                room = max(0, room - len(pairs))
                removed_pairs = set(sorted(removed_pairs)[:room])
            if source is not None and removed:
                pairs.update(self._incident(removed))
            if only is not None:
                pairs |= self._owning_pairs(node_ids, source)
            node_upserts = [
                (node_id, dict(self._nodes[node_id]))
                for node_id in node_ids
                if node_id in self._nodes
            ]
            edge_upserts = [
                (pair_source, target, seq, dict(attrs))
                for (pair_source, target) in pairs
                for seq, attrs in enumerate(self._edges.get((pair_source, target), {}).values())
            ]
            return {
                "node_upserts": node_upserts,
                "node_removals": removed,
                "edge_upserts": edge_upserts,
                "edge_removals": sorted(pairs | removed_pairs),
            }

    def _owning_pairs(self, node_ids: list[str], source: str | None) -> set[tuple[str, str]]:
        owned = (((self._nodes.get(node) or {}).get("artifact_id"), node) for node in node_ids)
        return {pair for pair in owned if pair in self._pending_pairs and self._mine(pair, source)}

    def pending_for(self, source: str | None) -> int:
        sets = (self._pending_nodes, self._pending_removed_nodes, self._pending_pairs)
        return self._count_mine((*sets, self._pending_removed_pairs), source)

    def index_pending_for(self, source: str | None) -> int:
        return self._count_mine((self._dirty_nodes, self._removed_nodes), source)

    def _count_mine(self, sets: tuple, source: str | None) -> int:
        with self._lock:
            return sum(1 for keys in sets for key in keys if self._mine(key, source))

    def owes_graph_delta(self) -> bool:
        with self._lock:
            return bool(
                self._pending_nodes
                or self._pending_pairs
                or self._pending_removed_nodes
                or self._pending_removed_pairs
            )

    def _forget_owners(self, keys: Any) -> None:
        for key in keys:
            if key in self._pending_nodes or key in self._pending_removed_nodes:
                continue
            if key in self._pending_pairs or key in self._pending_removed_pairs:
                continue
            if key in self._dirty_nodes or key in self._removed_nodes:
                continue
            self._owner.pop(key, None)

    def clear_graph_delta(self, delta: dict[str, Any]) -> None:
        with self._lock:
            self._pending_nodes.difference_update(
                node_id for node_id, _attrs in delta.get("node_upserts", ())
            )
            self._pending_removed_nodes.difference_update(delta.get("node_removals", ()))
            self._pending_pairs.difference_update(
                (source, target) for source, target, _seq, _attrs in delta.get("edge_upserts", ())
            )
            self._pending_removed_pairs.difference_update(delta.get("edge_removals", ()))
            self._forget_owners(
                [node_id for node_id, _attrs in delta.get("node_upserts", ())]
                + list(delta.get("node_removals", ()))
                + list(delta.get("edge_removals", ()))
            )

    def settled_node_link(self) -> dict[str, Any] | None:
        with self._lock:
            if (
                self._pending_nodes
                or self._pending_pairs
                or self._pending_removed_nodes
                or self._pending_removed_pairs
            ):
                return None
            return self.to_node_link()

    def mark_all_pending(self) -> None:
        with self._lock:
            self._pending_nodes = set(self._nodes)
            self._pending_pairs = set(self._edges)
            self._pending_removed_nodes = set()
            self._pending_removed_pairs = set()
            self._owner = {}

    def node_map(self):
        return self._nodes

    def iter_edges(self):
        return self._edges.items()

    def to_node_link(self):
        with self._lock:
            links = []
            for source, target in sorted(self._edges):
                parallel = self._edges[(source, target)]
                edge_rows = (
                    list(parallel.values())
                    if len(parallel) < 2
                    else sorted(
                        parallel.values(),
                        key=lambda data: json.dumps(data, sort_keys=True, separators=(",", ":")),
                    )
                )
                for key, data in enumerate(edge_rows):
                    links.append({"source": source, "target": target, "key": key, **data})
            return {
                "directed": True,
                "multigraph": True,
                "graph": {},
                "nodes": [self._nodes[node_id] for node_id in sorted(self._nodes)],
                "links": links,
            }

    @classmethod
    def from_stored(cls, nodes, edges):
        graph = cls()
        with graph._lock:
            node_map = graph._nodes
            blobs = graph._search_blobs
            type_counts = graph._type_counts
            for node_id, attrs in nodes:
                previous = node_map.get(node_id)
                if previous is not None:
                    graph._retype(previous.get("type"), None)
                    attrs = {**previous, **attrs}
                node_map[node_id] = attrs
                blobs[node_id] = _search_blob(attrs)
                node_type = attrs.get("type")
                if node_type is not None:
                    type_counts[str(node_type)] = type_counts.get(str(node_type), 0) + 1
            graph._dirty_nodes = set(node_map)
            edge_map = graph._edges
            count = 0
            for pair, parallel in edges:
                existing = edge_map.get(pair)
                if existing is None:
                    edge_map[pair] = parallel
                else:
                    for attrs in parallel.values():
                        existing[len(existing)] = attrs
                count += len(parallel)
                graph._link(*pair)
            graph._edge_count = count
        return graph

    @classmethod
    def from_node_link(cls, data):
        graph = cls()
        for node in data.get("nodes", []):
            graph.add_node(node.get("id"), **node)
        for edge in data.get("links", []):
            attrs = dict(edge)
            source = attrs.pop("source")
            target = attrs.pop("target")
            attrs.pop("key", None)
            graph.add_edge(source, target, **attrs)
        return graph
