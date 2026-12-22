from __future__ import annotations

import time
from collections.abc import Iterable, Iterator, Sequence
from contextlib import nullcontext
from typing import Any

from pheasant.persistence.graph_codec import _batched, edge_attrs
from pheasant.persistence.graph_rows import GraphRowStore
from pheasant.request_budget import DeadlineExceeded


class _NodeView:
    def __init__(self, graph: SqlGraph) -> None:
        self.graph = graph

    def __getitem__(self, key: str) -> dict[str, Any]:
        found = self.graph.rows.get_node(self.graph.kb_id, key)
        if found is None:
            raise KeyError(key)
        return found

    def __contains__(self, key: str) -> bool:
        return self.graph.rows.get_node(self.graph.kb_id, key) is not None

    def get(self, key: str, default: Any = None) -> Any:
        found = self.graph.rows.get_node(self.graph.kb_id, key)
        return default if found is None else found

    def __iter__(self) -> Iterator[str]:
        return (node_id for node_id, _attrs in self.graph.iter_nodes())

    def __call__(self, data: bool = False):
        if data:
            return list(self.graph.iter_nodes())
        return [node_id for node_id, _attrs in self.graph.iter_nodes()]


class _LazyNodeMap:
    _WHOLE_GRAPH_HINT = (
        "a store-backed node_map() answers get() only, because walking it is a "
        "full scan of the region. Use graph.iter_nodes() for a whole-graph pass "
        "(it streams, on both backends), or get() for point lookups."
    )

    def __init__(self, graph: SqlGraph) -> None:
        self.graph = graph
        self._seen: dict[str, dict[str, Any] | None] = {}

    def get(self, key: str, default: Any = None) -> Any:
        if key not in self._seen:
            self._seen[key] = self.graph.rows.get_node(self.graph.kb_id, key)
        found = self._seen[key]
        return default if found is None else found

    def prime(self, keys: Iterable[str]) -> None:
        missing = list(dict.fromkeys(key for key in keys if key not in self._seen))
        if not missing:
            return
        found = self.graph.rows.get_nodes(self.graph.kb_id, missing)
        for key in missing:
            self._seen[key] = found.get(key)

    def __iter__(self) -> Any:
        raise TypeError(self._WHOLE_GRAPH_HINT)

    def items(self) -> Any:
        raise TypeError(self._WHOLE_GRAPH_HINT)

    def keys(self) -> Any:
        raise TypeError(self._WHOLE_GRAPH_HINT)

    def values(self) -> Any:
        raise TypeError(self._WHOLE_GRAPH_HINT)

    def __len__(self) -> int:
        raise TypeError(f"{self._WHOLE_GRAPH_HINT} For a count, use number_of_nodes().")


class SqlGraph:
    is_stored_graph = True

    TYPE_COUNT_TTL = 2.0

    def __init__(self, state: Any, kb_id: str) -> None:
        self.rows = GraphRowStore(state)
        self.kb_id = kb_id
        self.nodes = _NodeView(self)
        self._types: dict[str, int] | None = None
        self._types_at = 0.0

    def reading(self):
        return nullcontext()

    def __contains__(self, node_id: str) -> bool:
        return self.rows.get_node(self.kb_id, node_id) is not None

    def has_node(self, node_id: str) -> bool:
        return node_id in self

    def __len__(self) -> int:
        return self.number_of_nodes()

    def number_of_nodes(self) -> int:
        return self.rows.counts(self.kb_id)[0]

    def number_of_edges(self) -> int:
        return self.rows.counts(self.kb_id)[1]

    def type_counts(self) -> dict[str, int]:
        now = time.monotonic()
        if self._types is None or now - self._types_at > self.TYPE_COUNT_TTL:
            self._types = self.rows.type_counts(self.kb_id)
            self._types_at = now
        return dict(self._types)

    def out_edges(self, node_id: str) -> list[tuple[str, str, dict[int, dict]]]:
        return self.out_edges_batch([node_id]).get(node_id, [])

    def out_edges_batch(
        self,
        node_ids: list[str],
        targets: list[str] | None = None,
        priority_types: Sequence[str] = (),
        limit_per_source: int | None = None,
        keys_only: bool = False,
    ) -> dict[str, list[tuple[str, str, dict[int, dict]]]]:
        extra = {"keys_only": True} if keys_only else {}
        return self.rows.out_edges(
            self.kb_id, node_ids, targets, priority_types, limit_per_source, **extra
        )

    def in_edges_batch(self, node_ids: list[str]) -> dict[str, list[tuple[str, str, dict]]]:
        state = self.rows.state
        grouped: dict[str, list[tuple[str, str, dict]]] = {}
        for batch in _batched(sorted(set(node_ids))):
            clause, params = state.dialect.in_clause("target", batch)
            current: tuple[str, str] | None = None
            edge_map: dict[int, Any] = {}
            for row in state.rows(
                f"SELECT * FROM graph_edges WHERE kb_id=? AND {clause}"
                " ORDER BY target, source, type, seq",
                (self.kb_id, *params),
            ):
                pair = (str(row["source"]), str(row["target"]))
                if pair != current:
                    current, edge_map = pair, {}
                    grouped.setdefault(pair[1], []).append((pair[0], pair[1], edge_map))
                edge_map[len(edge_map)] = edge_attrs(row)
        return grouped

    def prefetch_nodes(
        self, node_ids: list[str], materialized: bool = False
    ) -> dict[str, dict[str, Any]]:
        return self.rows.get_nodes(self.kb_id, node_ids, materialized)

    def search_candidates(
        self, node_index: Any, tokens: list[str], source_name: Any = None
    ) -> dict[str, dict[str, Any]] | None:
        built = node_index.candidate_query(tokens, source_name=source_name)
        if built is None:
            return None
        subquery, params = built
        try:
            found = self.rows.nodes_matching(self.kb_id, subquery, params, materialized=True)
        except DeadlineExceeded:
            raise
        except Exception:
            return None
        if found:
            return found
        return found if node_index.still_populated() else None

    def neighbors(self, node_id: str) -> list[str]:
        return [target for _source, target, _edges in self.out_edges(node_id)]

    def get_edge_data(self, source: str, target: str, default: Any = None) -> Any:
        for edge_source, edge_target, edge_map in self.out_edges(source):
            if edge_source == source and edge_target == target:
                return edge_map
        return default

    def node_map(self):
        return _LazyNodeMap(self)

    def search_blobs(self) -> dict[str, str]:
        return {}

    def iter_nodes(self) -> Iterator[tuple[str, dict[str, Any]]]:
        return self.rows.iter_nodes(self.kb_id)

    def filtered_nodes(self, **criteria: Any) -> Iterator[tuple[str, dict[str, Any]]]:
        return self.rows.filtered_nodes(self.kb_id, **criteria)

    def iter_edges(self) -> Iterator[tuple[tuple[str, str], dict[int, dict]]]:
        return self.rows.iter_edges(self.kb_id)

    def edges(self) -> list[tuple[tuple[str, str], dict[int, dict]]]:
        return list(self.iter_edges())

    def candidate_edges(
        self, tokens: list[str], source_name: Any = None, limit: int = 2000
    ) -> Iterator[tuple[tuple[str, str], dict[int, dict]]]:
        return self.rows.candidate_edges(self.kb_id, tokens, source_name, limit)

    def index_rows(self) -> list[tuple[str, str, str]]:
        from pheasant.graph.simple import _search_blob

        return [
            (node_id, str(attrs.get("source_id") or ""), _search_blob(attrs))
            for node_id, attrs in self.iter_nodes()
        ]

    def to_node_link(self) -> dict[str, Any]:
        nodes = [attrs for _node_id, attrs in self.iter_nodes()]
        links = []
        for (source, target), edge_map in self.iter_edges():
            for key, data in enumerate(edge_map.values()):
                links.append({"source": source, "target": target, "key": key, **data})
        return {
            "directed": True,
            "multigraph": True,
            "graph": {},
            "nodes": nodes,
            "links": links,
        }

    def _read_only(self, *_args: Any, **_kwargs: Any):
        raise TypeError(
            "SqlGraph is the serving read surface and cannot be mutated. The indexer "
            "builds into a SimpleMultiDiGraph and commits the delta through GraphStore; "
            "a write here would be a node that exists in one process and nowhere else."
        )

    add_node = _read_only
    add_edge = _read_only
    remove_nodes_from = _read_only
    remove_edges_from = _read_only
