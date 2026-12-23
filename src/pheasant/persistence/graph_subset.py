from __future__ import annotations

from typing import Any

from pheasant.persistence.graph_codec import edge_attrs_dict
from pheasant.persistence.graph_rows import GraphRowStore

FIRST = ("knowledge_base", "source", "repository", "directory", "file")


def node_link(
    state: Any,
    kb_id: str,
    *,
    node_limit: int,
    link_limit: int,
    node_types: set[str] | None = None,
    exclude_node_types: set[str] | None = None,
    source_id: str | None = None,
    source_ids: list[str] | None = None,
    exclude_source_ids: list[str] | None = None,
    artifact_ids: list[str] | None = None,
) -> dict[str, Any]:
    where, params = ["kb_id=?"], [kb_id]
    for clause, value in (
        ("type = ANY(?::text[])", sorted(node_types) if node_types else None),
        (
            "(type IS NULL OR type <> ALL(?::text[]))",
            sorted(exclude_node_types) if exclude_node_types else None,
        ),
        ("(source_id IS NULL OR source_id=?)", source_id or None),
        ("source_id = ANY(?::text[])", source_ids),
        ("(source_id IS NULL OR source_id <> ALL(?::text[]))", exclude_source_ids or None),
    ):
        if value is not None:
            where.append(clause)
            params.append(value)
    if artifact_ids is not None:
        where.append("(artifact_id = ANY(?::text[]) OR node_id = ANY(?::text[]))")
        params.extend((artifact_ids, artifact_ids))
    chosen = " AND ".join(where)
    matched = int(
        state.rows(f"SELECT COUNT(*) AS n FROM graph_nodes WHERE {chosen}", tuple(params))[0]["n"]
    )
    ids = [
        str(row["node_id"])
        for row in state.rows(
            f"SELECT node_id FROM graph_nodes WHERE {chosen} "
            "ORDER BY COALESCE(array_position(?::text[], type), 99), node_id LIMIT ?",
            (*params, list(FIRST), max(0, int(node_limit))),
        )
    ]
    rows = GraphRowStore(state)
    whole = source_ids is None and artifact_ids is None and not exclude_source_ids
    totals = rows.counts(kb_id) if whole else None
    held = rows.get_nodes(kb_id, ids, materialized=True)
    links: list[dict[str, Any]] = []
    parallel: dict[tuple[str, str], int] = {}
    for row in state.rows(
        "SELECT source, target, type, seq, source_id, attrs FROM graph_edges "
        "WHERE kb_id=? AND source = ANY(?::text[]) AND target = ANY(?::text[]) "
        "ORDER BY source, target, type, seq LIMIT ?",
        (kb_id, ids, ids, max(0, int(link_limit))),
    ):
        pair = (str(row["source"]), str(row["target"]))
        key = parallel.get(pair, 0)
        parallel[pair] = key + 1
        links.append({"source": pair[0], "target": pair[1], "key": key, **edge_attrs_dict(row)})
    return {
        "directed": True,
        "multigraph": True,
        "graph": {},
        "nodes": [{"id": node_id, **held[node_id]} for node_id in ids if node_id in held],
        "links": links,
        "total_nodes": int(totals[0]) if totals else matched,
        "total_links": int(totals[1]) if totals else len(links),
        "matched_nodes": matched,
        "filtered": len(where) > 1,
        "truncated": matched > len(ids),
    }
