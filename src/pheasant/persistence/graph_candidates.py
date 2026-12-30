from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from pheasant.graph.provenance import UNRANKED_EDGE_TYPES
from pheasant.persistence import label_index, workspace_scope
from pheasant.persistence.derived_indexes import EDGE_TYPE_INDEX
from pheasant.persistence.graph_codec import edge_attrs
from pheasant.persistence.pg_driver import planner_settings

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
    named = list(source_name) if isinstance(source_name, (list, tuple)) else [source_name]
    parts = label_index.query(tokens) if label_index.usable(store) else None
    few = bool(source_name) and label_index.small_scope(store, kb_id, named)
    if few:
        parts = None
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
    by_type = ""
    type_params: list[Any] = []
    if matched:
        clause, wanted = store.state.dialect.in_clause("e.type", matched)
        by_type = f"SELECT * FROM graph_edges e WHERE e.kb_id=? AND {clause}{source_clause}"
        type_params = [kb_id, *wanted, *source_params]
    ordered = " ORDER BY source, target, type, seq LIMIT ?"
    if parts is not None:
        halves = [(by_type, type_params)] if matched else []
        halves += [
            (
                f"SELECT * FROM graph_edges e WHERE e.kb_id=? AND e.{end} = "
                f"ANY(ARRAY(SELECT node_id FROM named)){source_clause}{_UNSCORED_CLAUSE}",
                [kb_id, *source_params, *_UNSCORED],
            )
            for end in ("source", "target")
        ]
        sql = (
            "WITH named AS MATERIALIZED (SELECT n.node_id FROM graph_nodes n WHERE n.kb_id=?"
            f" AND ({label_clause}) AND public.{label_index.FUNCTION}(n.label) @@ ?::tsquery) "
            + " UNION ".join(f"({half}{ordered})" for half, _ in halves)
            + ordered
        )
        params = [kb_id, *like, parts]
        for _, given in halves:
            params.extend([*given, int(limit)])
        params.append(int(limit))
    else:
        sql = (
            f"{by_type}{' UNION ' if matched else ''}"
            "SELECT DISTINCT e.* FROM graph_edges e JOIN graph_nodes n"
            " ON n.kb_id=e.kb_id AND (n.node_id=e.source OR n.node_id=e.target)"
            f" WHERE n.kb_id=? AND ({label_clause}) AND e.kb_id=?{source_clause}{_UNSCORED_CLAUSE}"
            f"{ordered}"
        )
        params = [*type_params, kb_id, *like, kb_id, *source_params, *_UNSCORED, int(limit)]
    current: tuple[str, str] | None = None
    parallel: dict[int, dict] = {}
    with planner_settings(**({"enable_seqscan": "off"} if few or parts is not None else {})):
        rows = store.state.rows(sql, tuple(params))
    for row in rows:
        pair = (str(row["source"]), str(row["target"]))
        if pair != current:
            if current is not None:
                yield current, parallel
            current, parallel = pair, {}
        parallel[len(parallel)] = edge_attrs(row)
    if current is not None:
        yield current, parallel


_EACH_TYPE = (
    "WITH RECURSIVE each(type) AS ("
    "(SELECT type FROM graph_edges WHERE kb_id=? ORDER BY type LIMIT 1) UNION ALL "
    "SELECT (SELECT e.type FROM graph_edges e WHERE e.kb_id=? AND e.type > each.type "
    "ORDER BY e.type LIMIT 1) FROM each WHERE each.type IS NOT NULL) "
    "SELECT type FROM each WHERE type IS NOT NULL"
)


def _vocabulary(state: Any, kb_id: str) -> tuple[str, ...]:
    with workspace_scope.pool(), workspace_scope.system():
        indexed = state.rows(
            "SELECT 1 AS ok FROM pg_index WHERE indexrelid = to_regclass(?) AND indisvalid",
            (EDGE_TYPE_INDEX,),
        )
        if indexed:
            with planner_settings(enable_seqscan="off", enable_sort="off", enable_bitmapscan="off"):
                rows = state.rows(_EACH_TYPE, (kb_id, kb_id))
        else:
            rows = state.rows("SELECT DISTINCT type FROM graph_edges WHERE kb_id=?", (kb_id,))
    return tuple(sorted(str(row["type"]) for row in rows if row["type"] is not None))


def edge_types(store: Any, kb_id: str) -> tuple[str, ...]:
    published = store.published_generation(kb_id)
    generation = published["generation_id"] if published else ""
    cached = store._edge_types.get(kb_id)
    if cached is not None and cached[0] == generation and generation:
        return cached[1]
    types = _vocabulary(store.state, kb_id)
    store._edge_types[kb_id] = (generation, types)
    return types
