"""The graph views for one knowledge base, and a summary that is not a walk.

The graph is one set of rows per region, and a pooled knowledge base's
sources (``<kb>~<name>``) sit in it beside the configured one's. The graph
views (``/graph``, ``/graph/slice``, ``/graph/neighbors``, ``/graph/path``,
``/graph/diagnostics``) used to refuse a pooled knowledge base outright and
show the configured one everything, the pooled sources included.
:class:`GraphScope` is the rule both now share: a pooled knowledge base sees
the nodes and edges of the sources it owns, and the configured one sees the
rest. A node or edge with no ``source_id`` (a shared entity or reference
stub, whose source is only its last writer) belongs to the configured view.
While no pooled knowledge base exists the configured scope is the whole
graph, and every payload is what it was.

:func:`diagnostics` is the Graph page's summary. It walked every edge in
Python under the read lock, on every request, on whichever process served
the graph. On a row-backed graph it is now five aggregate statements the
database answers from its indexes, and on every backend the result is kept
per published generation and scope: an unchanged graph is summarized once.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from pheasant.registry.kb_names import owned_source_names, pooled_source_names

__all__ = [
    "GraphScope",
    "diagnostics",
    "generation_of",
    "scope_for",
    "scope_neighbors",
    "scope_node_link",
    "scope_path",
    "scope_slice",
]


@dataclass(frozen=True)
class GraphScope:
    """Which sources' nodes and edges a view may show.

    ``include`` set: only those sources (a pooled knowledge base). Otherwise
    everything but ``exclude`` (the configured one, leaving the pooled ones
    out). Both empty is the whole graph.
    """

    include: frozenset[str] | None = None
    exclude: frozenset[str] = frozenset()
    knowledge_base: str | None = None
    artifact_ids: frozenset[str] | None = None
    revision: int | None = None

    @property
    def whole(self) -> bool:
        return self.include is None and not self.exclude and self.artifact_ids is None

    def admits(self, source_id: Any) -> bool:
        if self.include is not None:
            return source_id is not None and str(source_id) in self.include
        return source_id is None or str(source_id) not in self.exclude

    def admits_node(self, node: dict[str, Any] | None) -> bool:
        if not node or not self.admits(node.get("source_id")):
            return False
        if self.artifact_ids is None:
            return True
        if not self.artifact_ids:
            return False
        key = str(node.get("artifact_id") or node.get("id") or node.get("node_id") or "")
        return bool(key) and key in self.artifact_ids

    def admits_edge(self, edge: dict[str, Any] | None) -> bool:
        return bool(edge) and self.admits(edge.get("source_id"))

    def wire(self) -> dict[str, Any]:
        """The scope as graph-service parameters; empty for the whole graph."""

        if self.whole:
            return {}
        if self.include is not None:
            return {"source_ids": sorted(self.include)}
        return {"exclude_source_ids": sorted(self.exclude)}

    @classmethod
    def from_wire(cls, parameters: dict[str, Any]) -> GraphScope:
        include = parameters.get("source_ids")
        exclude = parameters.get("exclude_source_ids") or []
        return cls(
            include=frozenset(str(s) for s in include) if include is not None else None,
            exclude=frozenset(str(s) for s in exclude),
        )

    def describe(self) -> dict[str, Any]:
        return {
            "knowledge_base": self.knowledge_base,
            "sources": sorted(self.include) if self.include is not None else None,
            "excluded_sources": len(self.exclude),
            **(
                {"artifacts": len(self.artifact_ids), "revision": self.revision}
                if self.artifact_ids is not None
                else {}
            ),
        }


def scope_for(state: Any, configured: str, kb_id: str | None, *, context: Any = None) -> GraphScope:
    """The scope of ``kb_id`` (the configured knowledge base when ``None``)."""

    if context is not None:
        from pheasant.services import fluid_cut

        if fluid_cut.involves_virtual(context, kb_id, None):
            cut = fluid_cut.cut_for(context, kb_id)
            if cut is not None:
                return GraphScope(
                    include=cut.allowed_sources,
                    artifact_ids=cut.allowed_artifacts,
                    revision=cut.revision,
                    knowledge_base=cut.kb_id,
                )
    kb = kb_id or configured
    if kb != configured:
        return GraphScope(
            include=frozenset(owned_source_names(state, kb, configured)), knowledge_base=kb
        )
    return GraphScope(exclude=frozenset(pooled_source_names(state, configured)))


# --- the summary ---------------------------------------------------------

#: Summaries kept per (graph, generation, scope, top). Small: one per
#: knowledge base and page size is what the Graph page asks for.
_CACHE_SIZE = 32
_cache: OrderedDict[tuple, dict[str, Any]] = OrderedDict()
_cache_lock = threading.Lock()


def generation_of(graph: Any, engine: Any = None) -> str | None:
    """The published generation the summary is keyed by, when it is known."""

    rows, kb_id = getattr(graph, "rows", None), getattr(graph, "kb_id", None)
    if getattr(graph, "is_stored_graph", False) and rows is not None and kb_id:
        row = rows.published_generation(kb_id)
        return str(row["generation_id"]) if row and row.get("generation_id") else None
    return getattr(engine, "loaded_graph_generation", None) if engine is not None else None


def diagnostics(
    graph: Any, scope: GraphScope, top: int = 20, generation: str | None = None
) -> dict[str, Any]:
    """Structural health of the graph a scope can see: types, hubs, orphans."""

    top = max(1, int(top))
    remote = getattr(graph, "remote_diagnostics", None)
    if callable(remote):
        # The graph service keys its own cache by its own generation.
        return dict(remote(top=top, **scope.wire()))
    key = (
        id(graph),
        getattr(graph, "kb_id", None),
        generation,
        scope.include,
        scope.exclude,
        scope.artifact_ids,
        scope.revision,
        top,
    )
    if generation is not None:
        with _cache_lock:
            if key in _cache:
                _cache.move_to_end(key)
                return dict(_cache[key])
    if scope.artifact_ids is not None and not scope.artifact_ids:
        result = _shape({}, 0, 0, {}, 0, [], [])
    elif scope.artifact_ids is not None:
        result = _from_resident(graph, scope, top)
    elif getattr(graph, "is_stored_graph", False):
        result = _from_rows(graph.rows, graph.kb_id, scope, top)
    else:
        result = _from_resident(graph, scope, top)
    if not scope.whole:
        result["scope"] = scope.describe()
    result["generation"] = generation
    if generation is not None:
        with _cache_lock:
            _cache[key] = dict(result)
            while len(_cache) > _CACHE_SIZE:
                _cache.popitem(last=False)
    return result


def _shape(
    node_types: dict[str, int],
    total_nodes: int,
    total_links: int,
    edge_types: dict[str, int],
    orphan_count: int,
    orphan_sample: list[str],
    hubs: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "total_nodes": total_nodes,
        "total_links": total_links,
        "node_types": node_types,
        "edge_types": dict(sorted(edge_types.items(), key=lambda kv: -kv[1])),
        "orphan_count": orphan_count,
        "orphan_sample": orphan_sample[:20],
        "density": round(total_links / total_nodes, 3) if total_nodes else 0.0,
        "hubs": hubs,
    }


def _predicate(dialect: Any, column: str, scope: GraphScope) -> tuple[str, list[Any]]:
    if scope.include is not None:
        if not scope.include:
            return " AND 1=0", []
        clause, params = dialect.in_clause(column, sorted(scope.include))
        return f" AND {clause}", list(params)
    if scope.exclude:
        clause, params = dialect.in_clause(column, sorted(scope.exclude))
        return f" AND ({column} IS NULL OR NOT ({clause}))", list(params)
    return "", []


def _from_rows(rows: Any, kb_id: str, scope: GraphScope, top: int) -> dict[str, Any]:
    """Five aggregate statements, none of which brings a node or edge into Python."""

    state = rows.state
    dialect = state.dialect
    node_p, node_v = _predicate(dialect, "source_id", scope)
    edge_p, edge_v = _predicate(dialect, "source_id", scope)
    joined_p, joined_v = _predicate(dialect, "g.source_id", scope)
    orphan_p, orphan_v = _predicate(dialect, "n.source_id", scope)
    inner_p, inner_v = _predicate(dialect, "e.source_id", scope)

    type_rows = state.rows(
        f"SELECT type, COUNT(*) AS n FROM graph_nodes WHERE kb_id=?{node_p} GROUP BY type",
        (kb_id, *node_v),
    )
    node_types = {str(r["type"]): int(r["n"]) for r in type_rows if r["type"] is not None}
    edge_rows = state.rows(
        f"SELECT type, COUNT(*) AS n FROM graph_edges WHERE kb_id=?{edge_p} GROUP BY type",
        (kb_id, *edge_v),
    )
    edge_types = {str(r["type"]): int(r["n"]) for r in edge_rows}
    if scope.whole:
        total_nodes, total_links = rows.counts(kb_id)
    else:
        total_nodes = sum(int(r["n"]) for r in type_rows)
        total_links = sum(edge_types.values())

    hub_rows = state.rows(
        "SELECT d.node_id, SUM(d.n) AS degree FROM ("
        f"SELECT source AS node_id, COUNT(*) AS n FROM graph_edges WHERE kb_id=?{edge_p} "
        "GROUP BY source UNION ALL "
        f"SELECT target AS node_id, COUNT(*) AS n FROM graph_edges WHERE kb_id=?{edge_p} "
        "GROUP BY target) d "
        f"JOIN graph_nodes g ON g.kb_id=? AND g.node_id=d.node_id{joined_p} "
        "GROUP BY d.node_id ORDER BY degree DESC, d.node_id LIMIT ?",
        (kb_id, *edge_v, kb_id, *edge_v, kb_id, *joined_v, top),
    )
    hub_ids = [str(r["node_id"]) for r in hub_rows]
    attrs = rows.get_nodes(kb_id, hub_ids, materialized=True) if hub_ids else {}
    hubs = [
        {
            "node_id": node_id,
            "degree": int(r["degree"]),
            "label": (attrs.get(node_id) or {}).get("label"),
            "type": (attrs.get(node_id) or {}).get("type"),
        }
        for node_id, r in zip(hub_ids, hub_rows, strict=True)
    ]

    # Each NOT EXISTS is one seek: on the primary key's (kb_id, source)
    # prefix, and on idx_graph_edges_target.
    orphan_rows = state.rows(
        "SELECT n.node_id, COUNT(*) OVER () AS total FROM graph_nodes n "
        f"WHERE n.kb_id=?{orphan_p} "
        "AND NOT EXISTS (SELECT 1 FROM graph_edges e WHERE e.kb_id=n.kb_id "
        f"AND e.source=n.node_id{inner_p}) "
        "AND NOT EXISTS (SELECT 1 FROM graph_edges e WHERE e.kb_id=n.kb_id "
        f"AND e.target=n.node_id{inner_p}) "
        "ORDER BY n.node_id LIMIT 20",
        (kb_id, *orphan_v, *inner_v, *inner_v),
    )
    orphan_count = int(orphan_rows[0]["total"]) if orphan_rows else 0
    orphans = [str(r["node_id"]) for r in orphan_rows]
    return _shape(node_types, total_nodes, total_links, edge_types, orphan_count, orphans, hubs)


def _from_resident(graph: Any, scope: GraphScope, top: int) -> dict[str, Any]:
    """The walk, for a graph held in memory, where it is dict lookups under one lock."""

    # `iter_edges`/`node_map` hand back the live mappings rather than copying
    # every edge; both require holding `reading()` for the whole walk.
    with graph.reading():
        nodes = graph.node_map()
        degree: dict[str, int] = {}
        edge_types: dict[str, int] = {}
        total_links = 0
        for (source_id, target_id), edge_map in graph.iter_edges():
            for data in edge_map.values():
                if not scope.whole and not scope.admits_edge(data):
                    continue
                total_links += 1
                degree[source_id] = degree.get(source_id, 0) + 1
                degree[target_id] = degree.get(target_id, 0) + 1
                kind = str(data.get("type") or "unknown")
                edge_types[kind] = edge_types.get(kind, 0) + 1
        if scope.whole:
            node_types = graph.type_counts()
            total_nodes = graph.number_of_nodes()
            total_links = graph.number_of_edges()
        else:
            node_types = {}
            total_nodes = 0
        # An orphan is a node no edge touches. `iter_nodes`, not `nodes`: on
        # a store-backed graph that map answers `get` and nothing else.
        orphans: list[str] = []
        orphan_count = 0
        for node_id, data in graph.iter_nodes():
            if not scope.whole:
                if not scope.admits_node({"id": node_id, **data}):
                    continue
                total_nodes += 1
                if data.get("type") is not None:
                    kind = str(data.get("type"))
                    node_types[kind] = node_types.get(kind, 0) + 1
            if node_id not in degree:
                orphan_count += 1
                if len(orphans) < 20:
                    orphans.append(node_id)
        ranked = sorted(degree.items(), key=lambda item: (-item[1], item[0]))
        hubs = []
        for node_id, count in ranked:
            data = nodes.get(node_id) or {}
            if not scope.whole and not scope.admits_node({"id": node_id, **data}):
                continue
            hubs.append(
                {
                    "node_id": node_id,
                    "degree": count,
                    "label": data.get("label"),
                    "type": data.get("type"),
                }
            )
            if len(hubs) >= top:
                break
    return _shape(node_types, total_nodes, total_links, edge_types, orphan_count, orphans, hubs)


# --- the walks -----------------------------------------------------------


def scope_node_link(payload: dict[str, Any], scope: GraphScope) -> dict[str, Any]:
    """Keep what the scope admits; the totals become the scope's own."""

    if scope.whole:
        return payload
    nodes = [n for n in payload.get("nodes") or [] if scope.admits_node(n)]
    kept = {n.get("id") for n in nodes}
    links = [
        link
        for link in payload.get("links") or []
        if link.get("source") in kept and link.get("target") in kept and scope.admits_edge(link)
    ]
    matched = payload.get("matched_nodes", len(nodes))
    answer = dict(payload, nodes=nodes, links=links)
    answer["total_nodes"] = min(int(matched), int(payload.get("total_nodes") or matched))
    answer["total_links"] = len(links)
    answer["scope"] = scope.describe()
    return answer


def scope_slice(payload: dict[str, Any], scope: GraphScope) -> dict[str, Any]:
    """A slice keeps the nodes the scope admits and the links between them."""

    if scope.whole:
        return payload
    nodes = [n for n in payload.get("nodes") or [] if scope.admits_node(n)]
    kept = {n.get("id") for n in nodes}
    if payload.get("node_id") not in kept:
        return dict(payload, nodes=[], links=[], depths={}, truncated=False)
    links = [
        link
        for link in payload.get("links") or []
        if link.get("source") in kept and link.get("target") in kept and scope.admits_edge(link)
    ]
    depths = {k: v for k, v in (payload.get("depths") or {}).items() if k in kept}
    return dict(payload, nodes=nodes, links=links, depths=depths)


def scope_neighbors(
    payload: dict[str, Any], scope: GraphScope, start: dict[str, Any] | None
) -> dict[str, Any]:
    """Neighbours the scope admits, and none reached through one it does not."""

    if scope.whole:
        return payload
    if start is None or not scope.admits_node(start):
        return dict(payload, neighbors=[])
    reached = {payload.get("node_id")}
    kept = []
    for item in payload.get("neighbors") or []:
        path = item.get("path") or []
        if all(step in reached for step in path[:-1]) and scope.admits_node(item.get("node")):
            reached.add(item.get("node_id"))
            kept.append(item)
    return dict(payload, neighbors=kept)


def scope_path(payload: dict[str, Any], scope: GraphScope) -> dict[str, Any]:
    """A path through a node the scope does not admit is not one it can show."""

    if scope.whole or all(scope.admits_node(step) for step in payload.get("path") or []):
        return payload
    return dict(payload, found=False, hops=None, path=[])
