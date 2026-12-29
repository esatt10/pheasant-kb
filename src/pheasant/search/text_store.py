from __future__ import annotations

import logging
import math
import re
import time
from typing import Any

from pheasant.persistence import time_travel
from pheasant.persistence.state_store import StateStore
from pheasant.search.criteria import (
    arm_scope,
    path_scope_sql,
    section_needle,
    source_scope_sql,
)
from pheasant.search.criteria import (  # noqa: F401
    optional_row_value as _row_value,
)
from pheasant.search.criteria import (
    section_matches as section_matches,
)
from pheasant.search.criteria import (
    steering_exclusion_sql as _exclusion_sql,
)
from pheasant.search.observability import count_lexical
from pheasant.search.pg_textsearch import (
    bm25_counts_for,
    bm25_query_text,
    bm25_rows,
    warn_bm25_unavailable,
)
from pheasant.search.ranking import DEFAULT_RANKING, RankingParameters

logger = logging.getLogger(__name__)

_BM25_WEIGHTS = DEFAULT_RANKING.bm25_weights

_TS_RANK_WEIGHTS = DEFAULT_RANKING.ts_rank_weights

_TS_RANK_NORMALIZATION = 32

_POSTGRES_MAX_MATCH_TERMS = 4
_POSTGRES_MAX_RANK_TERMS = 12


def _structural_prior_sql(ranking: RankingParameters) -> str:
    return f"""(
    1.0
    + {ranking.depth_prior} * (length(artifacts.relative_path)
                        - length(replace(artifacts.relative_path, '/', '')))
    + CASE WHEN artifacts.relative_path LIKE '%/tests/%'
             OR artifacts.relative_path LIKE 'tests/%'
             OR artifacts.relative_path LIKE '%/test_%'
             OR artifacts.relative_path LIKE 'test_%'
             OR artifacts.relative_path LIKE '%_test.%'
           THEN {ranking.test_prior} ELSE 0.0 END
    + CASE WHEN artifacts.relative_path LIKE '%/samples/%'
             OR artifacts.relative_path LIKE 'samples/%'
             OR artifacts.relative_path LIKE '%/examples/%'
             OR artifacts.relative_path LIKE 'examples/%'
           THEN {ranking.sample_prior} ELSE 0.0 END
)"""


def _structural_prior(
    steering: Any,
    tokens: list[str],
    *,
    ranking: RankingParameters = DEFAULT_RANKING,
) -> tuple[str, list[object]]:
    prior = _structural_prior_sql(ranking)
    if not steering:
        return prior, []
    prefixes = steering.prefers(tokens)
    if not prefixes:
        return prior, []
    cases = " ".join("WHEN artifacts.relative_path LIKE ? THEN 1 " for _ in prefixes)
    params: list[object] = [f"{prefix.rstrip('/*')}%" for prefix in prefixes]
    return (
        f"GREATEST({ranking.prior_floor}, "
        f"{prior} - {ranking.prefer_bonus} * (CASE {cases} ELSE 0 END))",
        params,
    )


def _postgres_document_frequencies(
    state: Any, tokens: list[str], source_name: str | list[str] | None = None
) -> tuple[int, dict[str, int]]:
    if not tokens:
        return 0, {}
    if isinstance(source_name, list):
        source_join, scope_params = source_scope_sql("f.source_id", source_name, None)
        params: tuple[object, ...] = (list(tokens), *scope_params)
    else:
        source_join = " AND f.source_id = ?" if source_name else ""
        params = (list(tokens), source_name) if source_name else (list(tokens),)
    rows = state.rows(
        "SELECT t.term AS term, count(f.chunk_id) AS df "
        "FROM unnest(?::text[]) AS t(term) "
        "LEFT JOIN chunks_fts f ON f.search_vector @@ to_tsquery('simple', t.term) "
        f"{source_join} "
        "GROUP BY t.term",
        params,
    )
    return _postgres_total_chunks(state, source_name), {
        str(row["term"]): int(row["df"]) for row in rows
    }


def _postgres_total_chunks(state: Any, source_name: str | list[str] | None = None) -> int:
    if isinstance(source_name, list):
        scope_sql, scope_params = source_scope_sql("source_id", source_name, None)
        exact = state.rows(
            f"SELECT count(*) AS n FROM chunks_fts WHERE TRUE{scope_sql}", tuple(scope_params)
        )
        return int(exact[0]["n"]) if exact else 0
    if source_name:
        exact = state.rows(
            "SELECT count(*) AS n FROM chunks_fts WHERE source_id = ?", (source_name,)
        )
        return int(exact[0]["n"]) if exact else 0

    rows = state.rows(
        "SELECT reltuples AS estimate FROM pg_class WHERE oid = 'chunks_fts'::regclass"
    )
    estimate = int(rows[0]["estimate"]) if rows and rows[0]["estimate"] is not None else -1
    if estimate > 0:
        return estimate
    exact = state.rows("SELECT count(*) AS n FROM chunks_fts")
    return int(exact[0]["n"]) if exact else 0


def _idf(total_docs: int, document_frequency: int) -> float:
    df = max(0, int(document_frequency))
    n = max(df, int(total_docs))
    return math.log(1.0 + (n - df + 0.5) / (df + 0.5))


def _postgres_rank_expression(
    state: Any,
    tokens: list[str],
    source_name: str | list[str] | None = None,
    *,
    ranking: RankingParameters = DEFAULT_RANKING,
) -> tuple[str, list[object], list[str]]:
    unique = list(dict.fromkeys(tokens))
    weights = ranking.ts_rank_weights
    started = time.perf_counter()
    try:
        total, frequencies = _postgres_document_frequencies(state, unique, source_name)
    finally:
        from pheasant.request_budget import record_active_timing

        record_active_timing(
            "postgres_lexical_frequency",
            time.perf_counter() - started,
            query_terms=len(unique),
        )
    if not tokens or not total:
        return (
            f"ts_rank_cd('{{{weights}}}', chunks_fts.search_vector, "
            f"query_ts, {_TS_RANK_NORMALIZATION})",
            [],
            unique,
        )
    ranked_tokens = sorted(
        (token for token in unique if frequencies.get(token, 0) > 0),
        key=lambda token: (frequencies.get(token, 0), token),
    )
    if not ranked_tokens:
        ranked_tokens = unique
    match_tokens = ranked_tokens[:_POSTGRES_MAX_MATCH_TERMS]
    score_tokens = ranked_tokens[:_POSTGRES_MAX_RANK_TERMS]
    terms: list[str] = []
    params: list[object] = []
    for token in score_tokens:
        weight = _idf(total, frequencies.get(token, 0))
        terms.append(
            f"{weight:.6f} * ts_rank_cd('{{{weights}}}', chunks_fts.search_vector, "
            f"to_tsquery('simple', ?), {_TS_RANK_NORMALIZATION})"
        )
        params.append(token)
    return "(" + " + ".join(terms) + ")", params, match_tokens


class SearchStore:
    def __init__(self, state: StateStore, ranking: Any = None):
        self.state = state
        self.ranking = ranking

    def ranking_parameters(self) -> RankingParameters:
        resolver = self.ranking
        if resolver is None:
            return DEFAULT_RANKING
        current = getattr(resolver, "current", None)
        return current() if callable(current) else resolver

    def _memory_sql(self, policy: Any, now: str | None) -> tuple[str, str, list[object]]:
        if policy is None or now is None:
            return "", "", []
        from pheasant.artifacts.policy import sql_predicate

        condition, params = sql_predicate(policy, now=now, alias="memory_records")
        join = "LEFT JOIN memory_records ON memory_records.artifact_id = artifacts.id"
        return join, f" AND {condition}", list(params)

    def search(
        self,
        query: str,
        source_name: str | None = None,
        max_results: int = 10,
        section: str | None = None,
        memory_policy: Any = None,
        memory_now: str | None = None,
        steering: Any = None,
        path_prefix: str | None = None,
        exclude: Any = None,
        exclude_sources: list[str] | None = None,
        source_names: list[str] | None = None,
    ) -> list[dict]:
        scope = arm_scope(source_name, source_names)
        tokens = _query_tokens(query)
        if steering:
            tokens = steering.expand(tokens)
        match_expr = query

        ranking = self.ranking_parameters()
        prior_sql, prior_params = _structural_prior(steering, tokens, ranking=ranking)
        source_where, source_params = source_scope_sql(
            "chunks_fts.source_id", scope, exclude_sources
        )
        filter_where = source_where
        filter_params: list[object] = list(source_params)
        if section_needle(section):
            filter_where += " AND LOWER(COALESCE(chunks.heading_path, '')) LIKE ?"
            filter_params.append(f"%{section_needle(section)}%")
        scope_where, scope_params = path_scope_sql(path_prefix, exclude)
        filter_where += scope_where
        filter_params.extend(scope_params)
        memory_join, memory_where, memory_params = self._memory_sql(memory_policy, memory_now)
        filter_where += memory_where
        filter_params.extend(memory_params)
        exclusion_where, exclusion_params = _exclusion_sql(steering)
        filter_where += exclusion_where
        filter_params.extend(exclusion_params)

        joined_where = filter_where[len(source_where) :]
        joined_params = filter_params[len(source_params) :]
        rows: list[Any] | None = None
        past = time_travel.bound() is not None
        bm25_counts = None if past else bm25_counts_for(self.state, ranking)
        configured = getattr(self.state, "lexical_index", None) == "pg_textsearch"
        lexical: tuple[str, str] = ("tsvector", "weights_differ" if configured else "configured")
        if past:
            lexical = ("tsvector", "as_of")
        bm25_text = bm25_query_text(tokens) if bm25_counts else ""
        if bm25_counts and bm25_text:
            started = time.perf_counter()
            try:
                rows, path = bm25_rows(
                    self.state,
                    bm25_text,
                    bm25_counts,
                    prior_sql=prior_sql,
                    prior_params=prior_params,
                    memory_join=memory_join,
                    source_where=source_where,
                    source_params=source_params,
                    joined_where=joined_where,
                    joined_params=joined_params,
                    max_results=max_results,
                )
                lexical = ("pg_textsearch", path)
            except Exception:
                warn_bm25_unavailable()
                lexical = ("tsvector", "bm25_failed")
            finally:
                from pheasant.request_budget import record_active_timing

                record_active_timing(
                    "postgres_lexical_rank",
                    time.perf_counter() - started,
                    query_terms=len(tokens),
                    lexical_index="pg_textsearch",
                )
        elif bm25_counts:
            lexical = ("tsvector", "no_terms")
        if rows is None:
            rank_sql, rank_params, match_tokens = _postgres_rank_expression(
                self.state, tokens, scope, ranking=ranking
            )
            match_expr = " | ".join(match_tokens) if match_tokens else query
            params: list[object] = [
                *rank_params,
                *prior_params,
                match_expr,
                *filter_params,
                max_results,
            ]
            where = "search_vector @@ query_ts" + filter_where
            sql = f"""
                SELECT chunks_fts.chunk_id, chunks_fts.source_id, chunks_fts.artifact_id,
                       chunks_fts.path, chunks_fts.heading_path, chunks.text,
                       chunks.start_line, chunks.end_line, artifacts.path AS absolute_path,
                       artifacts.relative_path,
                       -{rank_sql} / {prior_sql} AS rank_score
                FROM chunks_fts
                JOIN chunks ON chunks.id = chunks_fts.chunk_id
                JOIN artifacts ON artifacts.id = chunks_fts.artifact_id
                CROSS JOIN to_tsquery('simple', ?) AS query_ts
                {memory_join}
                WHERE {where}
                ORDER BY rank_score LIMIT ?
                """
            try:
                started = time.perf_counter()
                try:
                    rows = self.state.rows(sql, tuple(params))
                finally:
                    from pheasant.request_budget import record_active_timing

                    record_active_timing(
                        "postgres_lexical_rank",
                        time.perf_counter() - started,
                        query_terms=len(tokens),
                    )
            except Exception:
                lexical = ("like", "query_failed")
                fallback_where = "(chunks.text LIKE ? OR artifacts.relative_path LIKE ?)"
                fallback_params: list[object] = [f"%{query}%", f"%{query}%"]
                source_sql, source_args = source_scope_sql(
                    "chunks.source_id", scope, exclude_sources
                )
                fallback_where += source_sql
                fallback_params.extend(source_args)
                if section_needle(section):
                    fallback_where += " AND LOWER(COALESCE(chunks.heading_path, '')) LIKE ?"
                    fallback_params.append(f"%{section_needle(section)}%")
                fallback_where += scope_where
                fallback_params.extend(scope_params)
                fallback_where += memory_where
                fallback_params.extend(memory_params)
                fallback_where += exclusion_where
                fallback_params.extend(exclusion_params)
                fallback_params.append(max_results)
                rows = self.state.rows(
                    f"""SELECT chunks.id AS chunk_id, chunks.source_id, chunks.artifact_id,
                    artifacts.relative_path AS path, chunks.heading_path, chunks.text,
                    chunks.start_line, chunks.end_line, artifacts.path AS absolute_path,
                    artifacts.relative_path, 0.0 AS rank_score
                    FROM chunks JOIN artifacts ON artifacts.id=chunks.artifact_id
                    {memory_join}
                    WHERE {fallback_where} LIMIT ?""",
                    tuple(fallback_params),
                )
        count_lexical(*lexical)
        results = []
        for i, row in enumerate(rows, start=1):
            raw_rank = float(row["rank_score"] or 0.0)
            score = (-raw_rank / (1.0 - raw_rank)) if raw_rank < 0 else 1.0
            results.append(_row_result(row, i, score, "full-text/path match"))
        return results


def _row_result(row, rank: int, score: float, reason: str) -> dict:
    heading_path = _row_value(row, "heading_path")
    chunk_detail = {
        "chunk_id": row["chunk_id"],
        "start_line": row["start_line"],
        "end_line": row["end_line"],
        "text_preview": (row["text"] or "")[:500],
    }
    provenance = {
        "source_id": row["source_id"],
        "path": row["absolute_path"],
        "relative_path": row["relative_path"],
    }
    if heading_path:
        chunk_detail["heading_path"] = heading_path
        provenance["heading_path"] = heading_path
    result = {
        "rank": rank,
        "node_id": row["artifact_id"],
        "chunk_id": row["chunk_id"],
        "type": "chunk",
        "title": row["relative_path"],
        "path": row["absolute_path"],
        "relative_path": row["relative_path"],
        "score": score,
        "reason": reason,
        "summary": (row["text"] or "")[:240],
        "chunks": [chunk_detail],
        "provenance": provenance,
    }
    if heading_path:
        result["heading_path"] = heading_path
    return result


_STOPWORDS = frozenset(
    """
    a an the this that these those there here it its
    i we you me my our your us they them their
    is are was were be been being am do does did doing done
    have has had having can could should would will shall may might must
    of to in on at by for from with without into onto about across over under
    and or not but if then than as so such via per
    what which who whom whose when where why how
    find finds locate locating search searching show shows tell tells give gives
    get gets list lists explain explaining describe describing
    please help need needs want wants use uses using used
    me about above below more most some any all each every
    file files document documents thing things stuff
    """.split()
)

QUERY_STOPWORDS = _STOPWORDS

_MIN_CONTENT_TOKENS = 1


def _query_tokens(query: str, drop_stopwords: bool = True) -> list[str]:
    tokens: set[str] = set()
    for raw in re.findall(r"[A-Za-z][A-Za-z0-9_]{1,}", query):
        tokens.add(raw.lower())
        for part in re.split(r"[_\W]+", raw):
            if len(part) > 1:
                tokens.add(part.lower())
        camel = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw)
        for part in camel.split():
            if len(part) > 1:
                tokens.add(part.lower())
    if drop_stopwords:
        content = {token for token in tokens if token not in _STOPWORDS}
        if len(content) >= _MIN_CONTENT_TOKENS:
            return sorted(content)
    return sorted(tokens)


_VOCAB_NOISE = frozenset(
    """
    self none true false null return def class import from print str int float bool
    list dict set tuple value values key keys name names type types data item items
    args kwargs param params result results test tests example examples new old
    http https www com org net html span div href src id class style
    """.split()
)


VOCAB_OVERFETCH = 4
VOCAB_SAMPLE_ROWS = 3000


def _vocabulary_sample(state: StateStore) -> str:
    held = state.rows(
        "SELECT SUM(GREATEST(reltuples, 0)) AS n FROM pg_class "
        "WHERE relkind = 'r' AND (oid = 'chunks_fts'::regclass OR oid IN "
        "(SELECT relid FROM pg_partition_tree('chunks_fts'::regclass)))"
    )
    total = float(held[0]["n"] or 0) if held else 0.0
    if total <= VOCAB_SAMPLE_ROWS:
        return ""
    return f" TABLESAMPLE SYSTEM ({100.0 * VOCAB_SAMPLE_ROWS / total:.4f}) REPEATABLE (0)"


def corpus_vocabulary(state: StateStore, limit: int = 64) -> list[tuple[str, int]]:
    try:
        rows = state.rows(
            "SELECT word AS term, ndoc AS doc FROM "
            f"ts_stat('SELECT search_vector FROM chunks_fts{_vocabulary_sample(state)}') "
            "WHERE length(word) > 3 AND word !~ '[0-9]' "
            "ORDER BY ndoc DESC, word ASC LIMIT ?",
            (limit * VOCAB_OVERFETCH,),
        )
    except Exception:
        logger.warning("Corpus vocabulary unavailable; returning an empty one", exc_info=True)
        return []
    out: list[tuple[str, int]] = []
    for row in rows:
        term = str(row["term"])
        if term in _STOPWORDS or term in _VOCAB_NOISE:
            continue
        out.append((term, int(row["doc"])))
        if len(out) >= limit:
            break
    return out
