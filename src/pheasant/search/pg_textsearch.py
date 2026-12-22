from __future__ import annotations

import logging
import re
import time
from typing import Any

from pheasant.persistence import workspace_scope
from pheasant.persistence.lexical_index import bm25_document_expression, bm25_index_name
from pheasant.persistence.pg_driver import planner_settings
from pheasant.search.ranking import RankingParameters

logger = logging.getLogger(__name__)

_BM25_CANDIDATE_FLOOR = 50
_BM25_CANDIDATE_FACTOR = 2
_BM25_SCAN_HEADROOM = 2
_BM25_SCAN_WIDEN = 8
_BM25_SCAN_CEILING = 8192
_BM25_EXACT_CEILING = 2000

INDEX_ORDER = {"enable_sort": "off", "enable_seqscan": "off", "enable_material": "off"}

_bm25_fallback_warned = False
_bm25_weights_warned = False


def warn_bm25_unavailable() -> None:
    global _bm25_fallback_warned
    if _bm25_fallback_warned:
        logger.debug("pg_textsearch query failed; ranked with tsvector", exc_info=True)
        return
    _bm25_fallback_warned = True
    logger.warning(
        "storage.lexical_index is 'pg_textsearch' but its query failed; ranking with "
        "the tsvector index until it works again. Restarting re-runs the migration "
        "that creates the BM25 index.",
        exc_info=True,
    )


def bm25_counts_for(state: Any, ranking: RankingParameters) -> tuple[int, ...] | None:
    global _bm25_weights_warned
    counts = getattr(state, "bm25_counts", None)
    if not counts:
        return None
    current = (
        ranking.title_weight,
        ranking.path_weight,
        ranking.heading_weight,
        ranking.text_weight,
    )
    if all(abs(float(w) - c) <= 1e-9 for w, c in zip(current, counts, strict=True)):
        return counts
    if not _bm25_weights_warned:
        _bm25_weights_warned = True
        logger.info(
            "Ranking column weights %s differ from the pg_textsearch index's %s; "
            "ranking with tsvector until the config's search.ranking matches",
            list(current),
            list(counts),
        )
    return None


_PARTITIONS_TTL_SECONDS = 30.0


def _partitions(state: Any, index: str, *, fresh: bool = False) -> list[tuple[str, str]]:
    cache = getattr(state, "_bm25_partitions", None)
    if cache is None:
        cache = {}
        try:
            state._bm25_partitions = cache
        except AttributeError:
            pass
    cached = cache.get(index)
    now = time.monotonic()
    if not fresh and cached is not None and now - cached[0] < _PARTITIONS_TTL_SECONDS:
        return cached[1]
    try:
        with workspace_scope.pool():
            rows = state.rows(
                "SELECT t.relname AS part, ci.relname AS idx FROM pg_inherits i "
                "JOIN pg_class ci ON ci.oid = i.inhrelid "
                "JOIN pg_index x ON x.indexrelid = ci.oid "
                "JOIN pg_class t ON t.oid = x.indrelid "
                "WHERE i.inhparent = to_regclass(?) ORDER BY t.relname",
                (index,),
            )
    except Exception:
        logger.debug("listing chunks_fts partitions failed", exc_info=True)
        rows = []
    found = [(str(row["part"]), str(row["idx"])) for row in rows]
    cache[index] = (now, found)
    return found


def scan_targets(state: Any, counts: tuple[int, ...]) -> list[tuple[str, str]]:
    index = bm25_index_name(counts)
    partitions = _partitions(state, index)
    if not partitions:
        return [("chunks_fts", index)]
    bound = workspace_scope.bound()
    if workspace_scope.REGION.enforced and bound not in (
        None,
        workspace_scope.ALL,
        workspace_scope.NONE,
    ):
        table = workspace_scope.partition_table(bound)
        own = [target for target in partitions if target[0] == table]
        if not own:
            partitions = _partitions(state, index, fresh=True)
            own = [target for target in partitions if target[0] == table]
        if own:
            return own
    return partitions


def bm25_query_text(tokens: list[str]) -> str:
    terms = re.findall(r"[a-z0-9]+", " ".join(tokens).lower())
    return " ".join(dict.fromkeys(terms))


def bm25_candidate_depth(max_results: int) -> int:
    return max(_BM25_CANDIDATE_FLOOR, max_results * _BM25_CANDIDATE_FACTOR)


def bm25_scan_limits(max_results: int, *, filtered: bool) -> list[int]:
    depth = bm25_candidate_depth(max_results)
    if not filtered:
        return [depth]
    limits = [depth * _BM25_SCAN_HEADROOM]
    while limits[-1] < _BM25_SCAN_CEILING:
        wider = limits[-1] * _BM25_SCAN_WIDEN
        limits.append(wider if wider * 2 <= _BM25_SCAN_CEILING else _BM25_SCAN_CEILING)
    return limits


def _relation(table: str) -> str:
    return "chunks_fts" if table == "chunks_fts" else f"{table} AS chunks_fts"


def _default_targets(counts: tuple[int, ...]) -> list[tuple[str, str]]:
    return [("chunks_fts", bm25_index_name(counts))]


def _scan(expression: str, query_text: str, targets: list[tuple[str, str]], scan_where: str) -> str:
    parts = [
        f"""(SELECT chunks_fts.chunk_id, chunks_fts.source_id, chunks_fts.artifact_id,
                       chunks_fts.path, chunks_fts.heading_path,
                       ({expression}) <@> to_bm25query('{query_text}', '{index}') AS bm25_cost
                FROM {_relation(table)}
                WHERE TRUE{scan_where}
                ORDER BY ({expression}) <@> '{index}:{query_text}'::bm25query
                LIMIT ?)"""
        for table, index in targets
    ]
    if len(parts) == 1:
        return parts[0]
    union = "\n UNION ALL \n".join(parts)
    return f"(SELECT * FROM ({union}) AS scanned ORDER BY bm25_cost, chunk_id LIMIT ?)"


def _reads_chunks(*parts: str) -> bool:
    return any(re.search(r"\bchunks\.", part) for part in parts)


_CHUNK_COLUMNS = "chunks.text, chunks.start_line, chunks.end_line"
_CHUNK_JOIN = "JOIN chunks ON chunks.id = chunks_fts.chunk_id"


def pg_textsearch_sql(
    query_text: str,
    counts: tuple[int, ...],
    *,
    prior_sql: str,
    prior_params: list[object],
    memory_join: str,
    filter_where: str,
    filter_params: list[object],
    max_results: int,
    scan_where: str = "",
    scan_params: list[object] | None = None,
    scan_limit: int | None = None,
    targets: list[tuple[str, str]] | None = None,
) -> tuple[str, list[object]]:
    expression = bm25_document_expression(counts, table="chunks_fts")
    targets = targets or _default_targets(counts)
    depth = bm25_candidate_depth(max_results)
    limit = scan_limit if scan_limit is not None else depth
    inside = _CHUNK_JOIN if _reads_chunks(prior_sql, memory_join, filter_where) else ""
    sql = f"""
    SELECT candidates.chunk_id, candidates.source_id, candidates.artifact_id, candidates.path,
           candidates.heading_path, {_CHUNK_COLUMNS}, absolute_path, relative_path,
           bm25_cost / prior AS rank_score, admits, passed, scanned
    FROM (
        SELECT *
        FROM (
            SELECT judged.*,
                   count(*) OVER () AS scanned,
                   count(*) FILTER (WHERE admits) OVER () AS passed
            FROM (
                SELECT chunks_fts.chunk_id, chunks_fts.source_id, chunks_fts.artifact_id,
                       chunks_fts.path, chunks_fts.heading_path, artifacts.path AS absolute_path,
                       artifacts.relative_path, chunks_fts.bm25_cost,
                       {prior_sql} AS prior,
                       COALESCE(chunks_fts.bm25_cost < 0{filter_where}, FALSE) AS admits
                FROM {_scan(expression, query_text, targets, scan_where)} AS chunks_fts
                {inside}
                JOIN artifacts ON artifacts.id = chunks_fts.artifact_id
                {memory_join}
            ) AS judged
        ) AS counted
        ORDER BY admits DESC, bm25_cost, chunk_id
        LIMIT ?
    ) AS candidates
    JOIN chunks ON chunks.id = candidates.chunk_id
    ORDER BY admits DESC, rank_score, chunk_id
    LIMIT ?
    """
    scans: list[object] = []
    for _target in targets:
        scans.extend([*(scan_params or []), limit])
    if len(targets) > 1:
        scans.append(limit)
    return sql, [*prior_params, *filter_params, *scans, depth, max_results]


def pg_textsearch_exact_sql(
    query_text: str,
    counts: tuple[int, ...],
    *,
    prior_sql: str,
    prior_params: list[object],
    memory_join: str,
    filter_where: str,
    filter_params: list[object],
    max_results: int,
    targets: list[tuple[str, str]] | None = None,
) -> tuple[str, list[object]]:
    expression = bm25_document_expression(counts, table="admitted")
    targets = targets or _default_targets(counts)
    depth = bm25_candidate_depth(max_results)
    inside = _CHUNK_JOIN if _reads_chunks(prior_sql, memory_join, filter_where) else ""
    parts = [
        f"""(SELECT {number} AS part, chunks_fts.chunk_id, chunks_fts.source_id,
               chunks_fts.artifact_id, chunks_fts.title, chunks_fts.path,
               chunks_fts.heading_path, chunks_fts.text, artifacts.path AS absolute_path,
               artifacts.relative_path, {prior_sql} AS prior
        FROM {_relation(table)}
        {inside}
        JOIN artifacts ON artifacts.id = chunks_fts.artifact_id
        {memory_join}
        WHERE TRUE{filter_where}
        LIMIT ?)"""
        for number, (table, _index) in enumerate(targets)
    ]
    union = "\n UNION ALL \n".join(parts)
    cost = " ".join(
        f"WHEN {number} THEN ({expression}) <@> to_bm25query('{query_text}', '{index}')"
        for number, (_table, index) in enumerate(targets)
    )
    sql = f"""
    SELECT candidates.chunk_id, candidates.source_id, candidates.artifact_id, candidates.path,
           candidates.heading_path, {_CHUNK_COLUMNS}, absolute_path, relative_path,
           bm25_cost / prior AS rank_score, scanned
    FROM (
        SELECT * FROM (
            SELECT admitted.*, count(*) OVER () AS scanned, CASE part {cost} END AS bm25_cost
            FROM (SELECT * FROM ({union}) AS united LIMIT ?) AS admitted
        ) AS scored
        WHERE bm25_cost < 0
        ORDER BY bm25_cost, chunk_id
        LIMIT ?
    ) AS candidates
    JOIN chunks ON chunks.id = candidates.chunk_id
    ORDER BY rank_score, chunk_id
    LIMIT ?
    """
    params: list[object] = []
    for _target in targets:
        params.extend([*prior_params, *filter_params, _BM25_EXACT_CEILING])
    return sql, [*params, _BM25_EXACT_CEILING, depth, max_results]


def _merged(scanned: list[Any], exact: list[Any], max_results: int) -> list[Any]:
    held = {str(row["chunk_id"]): row for row in [*exact, *scanned]}
    ordered = sorted(held.values(), key=lambda row: (row["rank_score"], str(row["chunk_id"])))
    return ordered[:max_results]


def bm25_rows(
    state: Any,
    query_text: str,
    counts: tuple[int, ...],
    *,
    prior_sql: str,
    prior_params: list[object],
    memory_join: str,
    source_where: str,
    source_params: list[object],
    joined_where: str,
    joined_params: list[object],
    max_results: int,
) -> tuple[list[Any], str]:
    filtered = bool(joined_where or memory_join)
    depth = bm25_candidate_depth(max_results)
    targets = scan_targets(state, counts)
    result: list[Any] = []
    for attempt, scan_limit in enumerate(bm25_scan_limits(max_results, filtered=filtered)):
        sql, params = pg_textsearch_sql(
            query_text,
            counts,
            prior_sql=prior_sql,
            prior_params=prior_params,
            memory_join=memory_join,
            filter_where=joined_where,
            filter_params=joined_params,
            max_results=max_results,
            scan_where=source_where,
            scan_params=source_params,
            scan_limit=scan_limit,
            targets=targets,
        )
        with planner_settings(**INDEX_ORDER):
            result = state.rows(sql, tuple(params))
        scanned = int(result[0]["scanned"]) if result else 0
        passed = int(result[0]["passed"]) if result else 0
        if passed >= depth or scanned < scan_limit:
            return [row for row in result if row["admits"]], ("widened" if attempt else "index")
    sql, params = pg_textsearch_exact_sql(
        query_text,
        counts,
        prior_sql=prior_sql,
        prior_params=prior_params,
        memory_join=memory_join,
        filter_where=source_where + joined_where,
        filter_params=[*source_params, *joined_params],
        max_results=max_results,
        targets=targets,
    )
    exact = state.rows(sql, tuple(params))
    if exact and int(exact[0]["scanned"]) < _BM25_EXACT_CEILING:
        return exact, "unfenced"
    return _merged([row for row in result if row["admits"]], exact, max_results), "unfenced"
