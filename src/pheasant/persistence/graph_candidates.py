from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from pheasant.graph.provenance import UNRANKED_EDGE_TYPES
from pheasant.persistence.graph_codec import edge_attrs

_UNSCORED = tuple(sorted(UNRANKED_EDGE_TYPES))
_UNSCORED_CLAUSE = f" AND e.type NOT IN ({','.join('?' for _ in _UNSCORED)})"


def candidate_edges(
    store: Any,
    kb_id: str,
    tokens: list[str],
    source_name: Any = None,
    limit: int = 2000,
) -> Iterator[tuple[tuple[str, str], dict[int, dict]]]:
    if not tokens:
        return
    like = [f"%{token}%" for token in tokens]
    label_clause = " OR ".join("LOWER(n.label) LIKE ?" for _ in like)
    if isinstance(source_name, (list, tuple)):
        names = list(source_name)
        if names:
            in_sql, in_params = store.state.dialect.in_clause("e.source_id", names)
            source_clause, source_params = f" AND {in_sql}", list(in_params)
        else:
            source_clause, source_params = " AND FALSE", []
    else:
        source_clause = " AND e.source_id=?" if source_name else ""
        source_params = [source_name] if source_name else []
    matched = [
        edge_type
        for edge_type in edge_types(store, kb_id)
        if edge_type not in UNRANKED_EDGE_TYPES
        and any(token in edge_type.lower() for token in tokens)
    ]
    sql, params = "", []
    if matched:
        clause, type_params = store.state.dialect.in_clause("e.type", matched)
        sql = f"SELECT * FROM graph_edges e WHERE e.kb_id=? AND {clause}{source_clause} UNION "
        params = [kb_id, *type_params, *source_params]
    sql += (
        "SELECT DISTINCT e.* FROM graph_edges e JOIN graph_nodes n"
        " ON n.kb_id=e.kb_id AND (n.node_id=e.source OR n.node_id=e.target)"
        f" WHERE n.kb_id=? AND ({label_clause}) AND e.kb_id=?{source_clause}{_UNSCORED_CLAUSE}"
        " ORDER BY source, target, type, seq LIMIT ?"
    )
    params.extend([kb_id, *like, kb_id, *source_params, *_UNSCORED, int(limit)])
    current: tuple[str, str] | None = None
    parallel: dict[int, dict] = {}
    for row in store.state.rows(sql, tuple(params)):
        pair = (str(row["source"]), str(row["target"]))
        if pair != current:
            if current is not None:
                yield current, parallel
            current, parallel = pair, {}
        parallel[len(parallel)] = edge_attrs(row)
    if current is not None:
        yield current, parallel


def edge_types(store: Any, kb_id: str) -> tuple[str, ...]:
    published = store.published_generation(kb_id)
    generation = published["generation_id"] if published else ""
    cached = store._edge_types.get(kb_id)
    if cached is not None and cached[0] == generation and generation:
        return cached[1]
    types = tuple(
        sorted(
            str(row["type"])
            for row in store.state.rows(
                "SELECT DISTINCT type FROM graph_edges WHERE kb_id=?", (kb_id,)
            )
            if row["type"] is not None
        )
    )
    store._edge_types[kb_id] = (generation, types)
    return types
