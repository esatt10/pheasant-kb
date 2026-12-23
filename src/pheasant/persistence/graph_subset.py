from __future__ import annotations

from collections import Counter
from typing import Any

from pheasant.persistence.graph_codec import edge_attrs_dict
from pheasant.persistence.graph_rows import GraphRowStore

FIRST = ("knowledge_base", "source", "repository", "directory", "file")
HOLDERS = ("source", "repository", "directory")
BETWEEN_DOCUMENTS = ("references", "imports", "embeds", "similar_to")
MAX_FOLDER_DEPTH = 12


def _most_linked(state: Any, kb_id: str, artifact_ids: list[str]) -> list[str]:
    degree: Counter[str] = Counter()
    for row in state.rows(
        "SELECT source, target FROM graph_edges WHERE kb_id=? AND type = ANY(?::text[]) "
        "AND source = ANY(?::text[]) AND target = ANY(?::text[])",
        (kb_id, list(BETWEEN_DOCUMENTS), artifact_ids, artifact_ids),
    ):
        if row["source"] != row["target"]:
            degree.update((str(row["source"]), str(row["target"])))
    return sorted(degree, key=lambda node_id: (-degree[node_id], node_id))


def _holders(state: Any, kb_id: str, node_ids: list[str], limit: int) -> list[str]:
    found: dict[str, None] = {}
    frontier = node_ids
    for _ in range(MAX_FOLDER_DEPTH):
        if not frontier or len(found) >= limit:
            break
        rows = state.rows(
            "SELECT DISTINCT e.source FROM graph_edges e JOIN graph_nodes n "
            "ON n.kb_id=e.kb_id AND n.node_id=e.source WHERE e.kb_id=? AND e.type='contains' "
            "AND e.target = ANY(?::text[]) AND n.type = ANY(?::text[])",
            (kb_id, frontier, list(HOLDERS)),
        )
        frontier = sorted({str(row["source"]) for row in rows} - set(found))
        found.update(dict.fromkeys(frontier))
    return list(found)[:limit]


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
    room = max(0, int(node_limit))
    first: list[str] = []
    if artifact_ids is not None:
        room -= room // 4
        first = _most_linked(state, kb_id, artifact_ids)[:room]
    ids: list[str] = []
    if first:
        picked = state.rows(
            f"SELECT node_id FROM graph_nodes WHERE {chosen} AND node_id = ANY(?::text[])",
            (*params, first),
        )
        ids = [str(row["node_id"]) for row in picked]
    ids += [
        str(row["node_id"])
        for row in state.rows(
            f"SELECT node_id FROM graph_nodes WHERE {chosen} AND node_id <> ALL(?::text[]) "
            "ORDER BY COALESCE(array_position(?::text[], type), 99), node_id LIMIT ?",
            (*params, ids, list(FIRST), room - len(ids)),
        )
    ]
    shown = len(ids)
    if artifact_ids is not None:
        hidden = exclude_node_types or set()
        kept = [kind for kind in HOLDERS if kind not in hidden]
        if kept and not node_types:
            above = _holders(state, kb_id, ids, room // 3)
            allowed = GraphRowStore(state).get_nodes(kb_id, above, materialized=True)
            ids += [node_id for node_id in above if allowed.get(node_id, {}).get("type") in kept]
    rows = GraphRowStore(state)
    whole = source_ids is None and artifact_ids is None and not exclude_source_ids
    totals = rows.counts(kb_id) if whole else None
    held = rows.get_nodes(kb_id, ids, materialized=True)
    links: list[dict[str, Any]] = []
    parallel: dict[tuple[str, str], int] = {}
    for row in state.rows(
        "SELECT source, target, type, seq, source_id, attrs FROM graph_edges "
        "WHERE kb_id=? AND source = ANY(?::text[]) AND target = ANY(?::text[]) "
        "AND (? OR type <> 'indexes') ORDER BY source, target, type, seq LIMIT ?",
        (kb_id, ids, ids, artifact_ids is None, max(0, int(link_limit))),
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
        "truncated": matched > shown,
    }
