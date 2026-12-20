from __future__ import annotations

import logging
import re
from typing import Any

from pheasant.persistence.lexical_index import bm25_document_expression, bm25_index_name
from pheasant.search.ranking import RankingParameters

logger = logging.getLogger(__name__)

_BM25_CANDIDATE_FLOOR = 50
_BM25_CANDIDATE_FACTOR = 2
_BM25_SCAN_HEADROOM = 2
_BM25_SCAN_WIDEN = 8
_BM25_SCAN_CEILING = 8192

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
        limits.append(min(_BM25_SCAN_CEILING, limits[-1] * _BM25_SCAN_WIDEN))
    return limits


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
) -> tuple[str, list[object]]:
    expression = bm25_document_expression(counts, table="chunks_fts")
    index = bm25_index_name(counts)
    depth = bm25_candidate_depth(max_results)
    limit = scan_limit if scan_limit is not None else depth
    sql = f"""
    SELECT chunk_id, source_id, artifact_id, path, heading_path, text,
           start_line, end_line, absolute_path, relative_path,
           bm25_cost / prior AS rank_score, admits, passed, scanned
    FROM (
        SELECT *
        FROM (
            SELECT judged.*,
                   count(*) OVER () AS scanned,
                   count(*) FILTER (WHERE admits) OVER () AS passed
            FROM (
                SELECT chunks_fts.chunk_id, chunks_fts.source_id, chunks_fts.artifact_id,
                       chunks_fts.path, chunks_fts.heading_path, chunks.text,
                       chunks.start_line, chunks.end_line, artifacts.path AS absolute_path,
                       artifacts.relative_path, chunks_fts.bm25_cost,
                       {prior_sql} AS prior,
                       COALESCE(chunks_fts.bm25_cost < 0{filter_where}, FALSE) AS admits
                FROM (
                    SELECT chunks_fts.chunk_id, chunks_fts.source_id, chunks_fts.artifact_id,
                           chunks_fts.path, chunks_fts.heading_path,
                           ({expression}) <@> to_bm25query('{query_text}', '{index}') AS bm25_cost
                    FROM chunks_fts
                    WHERE TRUE{scan_where}
                    ORDER BY ({expression}) <@> '{index}:{query_text}'::bm25query
                    LIMIT ?
                ) AS chunks_fts
                JOIN chunks ON chunks.id = chunks_fts.chunk_id
                JOIN artifacts ON artifacts.id = chunks_fts.artifact_id
                {memory_join}
            ) AS judged
        ) AS counted
        ORDER BY admits DESC, bm25_cost, chunk_id
        LIMIT ?
    ) AS candidates
    ORDER BY admits DESC, rank_score, chunk_id
    LIMIT ?
    """
    return sql, [*prior_params, *filter_params, *(scan_params or []), limit, depth, max_results]


def pg_textsearch_unfenced_sql(
    query_text: str,
    counts: tuple[int, ...],
    *,
    prior_sql: str,
    prior_params: list[object],
    memory_join: str,
    filter_where: str,
    filter_params: list[object],
    max_results: int,
) -> tuple[str, list[object]]:
    expression = bm25_document_expression(counts, table="chunks_fts")
    index = bm25_index_name(counts)
    depth = bm25_candidate_depth(max_results)
    sql = f"""
    SELECT chunk_id, source_id, artifact_id, path, heading_path, text,
           start_line, end_line, absolute_path, relative_path,
           bm25_cost / prior AS rank_score
    FROM (
        SELECT chunks_fts.chunk_id, chunks_fts.source_id, chunks_fts.artifact_id,
               chunks_fts.path, chunks_fts.heading_path, chunks.text,
               chunks.start_line, chunks.end_line, artifacts.path AS absolute_path,
               artifacts.relative_path,
               ({expression}) <@> to_bm25query('{query_text}', '{index}') AS bm25_cost,
               {prior_sql} AS prior
        FROM chunks_fts
        JOIN chunks ON chunks.id = chunks_fts.chunk_id
        JOIN artifacts ON artifacts.id = chunks_fts.artifact_id
        {memory_join}
        WHERE TRUE{filter_where}
        ORDER BY ({expression}) <@> '{index}:{query_text}'::bm25query
        LIMIT ?
    ) AS candidates
    WHERE bm25_cost < 0
    ORDER BY rank_score, chunk_id
    LIMIT ?
    """
    return sql, [*prior_params, *filter_params, depth, max_results]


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
        )
        result = state.rows(sql, tuple(params))
        scanned = int(result[0]["scanned"]) if result else 0
        passed = int(result[0]["passed"]) if result else 0
        if passed >= depth or scanned < scan_limit:
            return [row for row in result if row["admits"]], ("widened" if attempt else "index")
    sql, params = pg_textsearch_unfenced_sql(
        query_text,
        counts,
        prior_sql=prior_sql,
        prior_params=prior_params,
        memory_join=memory_join,
        filter_where=source_where + joined_where,
        filter_params=[*source_params, *joined_params],
        max_results=max_results,
    )
    return state.rows(sql, tuple(params)), "unfenced"
