"""Postgres bytes the chunk tables stop paying: reuse lookup, lz4 text, the optional GIN."""

from __future__ import annotations

from typing import Any

from pheasant.persistence.derived_indexes import migrate_derived_indexes
from pheasant.persistence.lexical_index import TSVECTOR_INDEX, reconcile_tsvector_index
from pheasant.sync.engine import SyncEngine


def _indexes(state: Any, table: str) -> set[str]:
    rows = state.rows("SELECT indexname FROM pg_indexes WHERE tablename=?", (table,))
    return {str(row["indexname"]) for row in rows}


def test_text_hash_is_indexed_for_embedding_reuse(loaded_config) -> None:
    engine = SyncEngine(loaded_config, defer_persisted_graph_load=True)
    try:
        migrate_derived_indexes(engine.state)  # a second boot is harmless
        assert "idx_chunks_text_hash" in _indexes(engine.state, "chunks")
    finally:
        engine.close()


def test_chunk_text_is_compressed_with_lz4_where_the_server_has_it(loaded_config) -> None:
    engine = SyncEngine(loaded_config, defer_persisted_graph_load=True)
    try:
        state = engine.state
        supported = state.rows(
            "SELECT 1 FROM pg_settings WHERE name = 'default_toast_compression' "
            "AND 'lz4' = ANY(enumvals)"
        )
        rows = state.rows(
            "SELECT c.relname AS tbl, a.attcompression AS method FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid "
            "WHERE c.relname IN ('chunks', 'chunks_fts') AND a.attname = 'text'"
        )
        methods = {str(row["tbl"]): str(row["method"] or "") for row in rows}
        assert set(methods) == {"chunks", "chunks_fts"}
        expected = "l" if supported else ""
        assert methods == {"chunks": expected, "chunks_fts": expected}
    finally:
        engine.close()


def test_the_tsvector_index_follows_the_setting(loaded_config) -> None:
    engine = SyncEngine(loaded_config, defer_persisted_graph_load=True)
    state = engine.state
    saved = (state.lexical_index, state.keep_tsvector_index)
    try:
        # Under pg_textsearch, asked to drop it: gone, column kept.
        state.lexical_index, state.keep_tsvector_index = "pg_textsearch", False
        reconcile_tsvector_index(state)
        assert TSVECTOR_INDEX not in _indexes(state, "chunks_fts")
        assert "search_vector" in state.backend.table_columns("chunks_fts")
        reconcile_tsvector_index(state)  # idempotent

        # Under tsvector it is what every search uses: rebuilt whatever the setting.
        state.lexical_index = "tsvector"
        reconcile_tsvector_index(state)
        assert TSVECTOR_INDEX in _indexes(state, "chunks_fts")

        # The default keeps it under pg_textsearch too.
        state.lexical_index, state.keep_tsvector_index = "pg_textsearch", True
        reconcile_tsvector_index(state)
        assert TSVECTOR_INDEX in _indexes(state, "chunks_fts")
    finally:
        state.lexical_index, state.keep_tsvector_index = saved
        engine.close()


def test_the_setting_reaches_the_store(loaded_config) -> None:
    from pheasant.config.schema import PheasantConfig
    from pheasant.persistence.state_store import StateStore

    data = loaded_config.model_dump(mode="json")
    data["storage"]["keep_tsvector_index"] = False
    store = StateStore.from_config(PheasantConfig.model_validate(data))
    try:
        assert store.keep_tsvector_index is False
    finally:
        store.close()
