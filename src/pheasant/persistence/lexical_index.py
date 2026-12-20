from __future__ import annotations

import logging
from typing import Any

from pheasant.persistence.sql import Dialect

logger = logging.getLogger(__name__)

LEXICAL_INDEXES = ("pg_textsearch", "tsvector")

BM25_COLUMNS = ("title", "path", "heading_path", "text")


def bm25_repeat_counts(weights: tuple[float, ...]) -> tuple[int, ...]:
    counts = tuple(int(round(float(weight))) for weight in weights)
    if any(abs(float(w) - c) > 1e-9 for w, c in zip(weights, counts, strict=True)):
        raise ValueError(
            "storage.lexical_index 'pg_textsearch' (the Postgres default) needs "
            "whole-number column weights (search.ranking title/path/heading/text), "
            f"got {list(weights)}. Round them, or set storage.lexical_index: tsvector."
        )
    if not any(counts):
        raise ValueError(
            "storage.lexical_index 'pg_textsearch' needs a non-zero column weight; "
            "set one, or set storage.lexical_index: tsvector."
        )
    return counts


def bm25_index_name(counts: tuple[int, ...]) -> str:
    return "idx_chunks_fts_bm25_w" + "_".join(str(count) for count in counts)


def bm25_document_expression(counts: tuple[int, ...], *, table: str = "") -> str:
    parts = []
    for column, count in zip(BM25_COLUMNS, counts, strict=True):
        if count <= 0:
            continue
        qualified = f"{table}.{column}" if table else column
        flat = f"regexp_replace(coalesce({qualified}, ''), '[^a-zA-Z0-9]+', ' ', 'g')"
        parts.append(f"repeat({flat} || ' ', {count})")
    return " || ".join(parts)


def postgres_bm25_ddl(counts: tuple[int, ...]) -> str:
    return (
        f"CREATE INDEX IF NOT EXISTS {bm25_index_name(counts)} ON chunks_fts "
        f"USING bm25 (({bm25_document_expression(counts)})) WITH (text_config='simple')"
    )


def validate_lexical_index(name: str, dialect: Dialect) -> str:
    name = str(name).strip().lower()
    if name not in LEXICAL_INDEXES:
        raise ValueError(
            f"Unknown storage.lexical_index {name!r}; expected one of {', '.join(LEXICAL_INDEXES)}"
        )
    return name


def migrate_lexical_index(store: Any) -> None:
    if store.lexical_index is None:
        return
    reconcile_tsvector_index(store)
    wanted = bm25_index_name(store.bm25_counts) if store.bm25_counts else None
    present = {
        str(row["indexname"])
        for row in store.rows(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'chunks_fts' "
            "AND indexname LIKE 'idx_chunks_fts_bm25_%'"
        )
    }
    stale = sorted(present - {wanted})
    if stale:
        logger.info("Dropping pg_textsearch indexes no longer configured: %s", stale)
        for name in stale:
            store.conn.execute(f"DROP INDEX IF EXISTS {name}")
        store.conn.commit()
    if wanted is None or wanted in present:
        return
    try:
        store.conn.execute("CREATE EXTENSION IF NOT EXISTS pg_textsearch")
        store.conn.commit()
    except Exception as exc:
        store.conn.rollback()
        raise RuntimeError(
            "storage.lexical_index is 'pg_textsearch' but the extension could not "
            f"be created ({exc}). It needs PostgreSQL 17 or newer with "
            "shared_preload_libraries = 'pg_textsearch', and CREATE EXTENSION "
            "pg_textsearch run once by a superuser if pheasant's role is not one. "
            "Set storage.lexical_index: tsvector to run without it."
        ) from exc
    logger.info("Building pg_textsearch BM25 index %s on chunks_fts", wanted)
    store.conn.execute(postgres_bm25_ddl(store.bm25_counts))
    store.conn.commit()


TSVECTOR_INDEX = "idx_chunks_fts_vector"


def reconcile_tsvector_index(store: Any) -> None:
    keep = bool(getattr(store, "keep_tsvector_index", True))
    wanted = store.lexical_index != "pg_textsearch" or keep
    present = bool(
        store.rows(
            "SELECT 1 FROM pg_indexes WHERE tablename = 'chunks_fts' AND indexname = ?",
            (TSVECTOR_INDEX,),
        )
    )
    if wanted == present:
        return
    if wanted:
        logger.info("Building the tsvector index %s on chunks_fts", TSVECTOR_INDEX)
        store.conn.execute(
            f"CREATE INDEX IF NOT EXISTS {TSVECTOR_INDEX} ON chunks_fts USING GIN (search_vector)"
        )
    else:
        logger.info("Dropping %s: pg_textsearch ranks searches here", TSVECTOR_INDEX)
        store.conn.execute(f"DROP INDEX IF EXISTS {TSVECTOR_INDEX}")
    store.conn.commit()
