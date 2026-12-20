from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from typing import Any

_KEY_COLUMNS = "e.kb_id, e.source, e.target, e.type, e.seq, NULL AS source_id, NULL AS attrs"

_LITERAL_TYPE = re.compile(r"^[a-z_]+$")


def ranked_frontier(where: str, priority_types: Sequence[str], limited: bool) -> str:
    if priority_types:
        placeholders = ",".join("?" for _ in priority_types)
        priority = f"MIN(CASE WHEN type IN ({placeholders}) THEN 0 ELSE 1 END)"
    else:
        priority = "MIN(0)"
    ranked = (
        f"SELECT *, {priority} OVER (PARTITION BY source, target) AS rank_group"
        f" FROM graph_edges WHERE {where}"
    )
    order = " ORDER BY source, rank_group, target, type, seq"
    if not limited:
        return f"WITH ranked AS ({ranked}) SELECT * FROM ranked{order}"
    return (
        f"WITH ranked AS ({ranked}),"
        " numbered AS (SELECT *, DENSE_RANK() OVER"
        " (PARTITION BY source ORDER BY rank_group, target) AS pair_rank FROM ranked)"
        f" SELECT * FROM numbered WHERE pair_rank <= ?{order}"
    )


def bounded_rows(
    state: Any,
    kb_id: str,
    sources: list[str],
    priority_types: Sequence[str],
    limit: int,
    keys_only: bool = False,
) -> Iterator[Any]:
    columns = _KEY_COLUMNS if keys_only else "e.*"
    yield from _postgres_rows(state, kb_id, sources, priority_types, limit, columns)


def _arms(dialect: Any, source_ref: str, priority_types: Sequence[str]) -> tuple[str, list[Any]]:
    every = (
        "SELECT * FROM (SELECT DISTINCT target, {rank} AS rank_group FROM graph_edges"
        f" WHERE kb_id = ? AND source = {source_ref} ORDER BY target LIMIT ?) AS every_target"
    )
    if not priority_types:
        return every.format(rank=0), []
    clause, values = _type_clause(dialect, priority_types)
    first = (
        "SELECT * FROM (SELECT DISTINCT target, 0 AS rank_group FROM graph_edges"
        f" WHERE kb_id = ? AND source = {source_ref} AND {clause}"
        " ORDER BY target LIMIT ?) AS priority_target"
    )
    return f"{first} UNION ALL {every.format(rank=1)}", values


def _type_clause(dialect: Any, priority_types: Sequence[str]) -> tuple[str, list[Any]]:
    types = list(priority_types)
    if not all(_LITERAL_TYPE.match(str(value)) for value in types):
        return dialect.in_clause("type", types)
    if len(types) == 1:
        return f"type = '{types[0]}'", []
    return "type IN (" + ",".join(f"'{value}'" for value in types) + ")", []


def _arm_params(
    kb_id: str,
    priority_types: Sequence[str],
    limit: int,
    source: str | None,
    type_values: list[Any],
) -> list[Any]:
    def scan(*middle: Any) -> list[Any]:
        return [kb_id, *([source] if source is not None else []), *middle, limit]

    if not priority_types:
        return scan()
    return [*scan(*type_values), *scan()]


def _source_statement(
    dialect: Any, source_ref: str, priority_types: Sequence[str], columns: str
) -> tuple[str, list[Any]]:
    arms, values = _arms(dialect, source_ref, priority_types)
    statement = (
        f"SELECT {columns}, p.rank_group FROM ("
        " SELECT c.target, MIN(c.rank_group) AS rank_group"
        f" FROM ({arms}) AS c GROUP BY c.target"
        " ORDER BY MIN(c.rank_group), c.target LIMIT ?"
        ") AS p JOIN graph_edges e"
        " ON e.kb_id = ? AND e.source = ? AND e.target = p.target"
        " ORDER BY p.rank_group, p.target, e.type, e.seq"
    )
    return statement, values


def _postgres_rows(
    state: Any,
    kb_id: str,
    sources: list[str],
    priority_types: Sequence[str],
    limit: int,
    columns: str,
) -> Iterator[Any]:
    arms, values = _arms(state.dialect, "s.source", priority_types)
    statement = (
        "SELECT x.* FROM unnest(CAST(? AS text[])) AS s(source)"
        " CROSS JOIN LATERAL ("
        f" SELECT {columns}, p.rank_group FROM ("
        " SELECT c.target, MIN(c.rank_group) AS rank_group"
        f" FROM ({arms}) AS c GROUP BY c.target"
        " ORDER BY MIN(c.rank_group), c.target LIMIT ?"
        ") AS p JOIN graph_edges e"
        " ON e.kb_id = ? AND e.source = s.source AND e.target = p.target"
        ") AS x ORDER BY x.source, x.rank_group, x.target, x.type, x.seq"
    )
    params = [
        list(sources),
        *_arm_params(kb_id, priority_types, limit, None, values),
        limit,
        kb_id,
    ]
    yield from state.rows(statement, tuple(params))
