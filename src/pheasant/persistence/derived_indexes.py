from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

HIERARCHY_EDGE_TYPE = "contains"
EDGE_TYPE_INDEX = "idx_graph_edges_type"
BUILD_TIMEOUT = "120s"

logger = logging.getLogger(__name__)


def migrate_derived_indexes(store: Any) -> None:
    from pheasant.persistence import team_schema, usage_ledger

    usage_ledger.protect(store)
    team_schema.protect(store)
    _artifact_terms_node_lookup(store)
    _graph_edges_hierarchy(store)
    _graph_artifact_lookup(store)
    _graph_edge_types(store)
    _pending_links(store)
    _source_mutation_lookup(store)
    _chunks_text_hash_lookup(store)
    _large_text_compression(store)
    from pheasant.persistence import workspace_rls
    from pheasant.persistence.node_index_schema import POSTGRES_SCHEMA

    store.conn.executescript(POSTGRES_SCHEMA)
    store.conn.commit()
    workspace_rls.migrate(store)
    from pheasant.persistence import private_scope

    private_scope.migrate(store)


def _applied(store: Any, marker: str) -> bool:
    return bool(store.rows("SELECT value FROM pheasant_schema_meta WHERE key=?", (marker,)))


def _record(store: Any, marker: str) -> None:
    store.conn.execute(
        "INSERT INTO pheasant_schema_meta(key, value, updated_at) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
        "updated_at=excluded.updated_at",
        (marker, "1", datetime.now(UTC).isoformat()),
    )
    store.conn.commit()


def _source_mutation_lookup(store: Any) -> None:
    marker = "source_mutation_lookup_v1"
    if _applied(store, marker):
        return
    for table in ("chunks", "symbols", "artifact_terms", "memory_records"):
        store.conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{table}_source_id ON {table}(source_id)"
        )
    _record(store, marker)


def _artifact_terms_node_lookup(store: Any) -> None:
    marker = "artifact_terms_node_lookup_v2"
    if _applied(store, marker):
        return
    store.conn.execute("DROP INDEX IF EXISTS idx_artifact_terms_node_lookup")
    store.conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_artifact_terms_type_artifact "
        "ON artifact_terms(node_type, artifact_id)"
    )
    _record(store, marker)


def _graph_edges_hierarchy(store: Any) -> None:
    marker = "graph_edges_hierarchy_v1"
    if _applied(store, marker):
        return
    store.conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_graph_edges_hierarchy "
        f"ON graph_edges(kb_id, source, target) WHERE type = '{HIERARCHY_EDGE_TYPE}'"
    )
    _record(store, marker)


def _graph_edge_types(store: Any) -> None:
    marker = "graph_edge_types_v1"
    if _applied(store, marker):
        return
    store.conn.commit()
    if _build_beside_writers(
        store,
        EDGE_TYPE_INDEX,
        f"CREATE INDEX CONCURRENTLY {EDGE_TYPE_INDEX} ON graph_edges(kb_id, type)",
    ):
        _record(store, marker)


def _build_beside_writers(store: Any, name: str, statement: str) -> bool:
    from pheasant.persistence import pg_driver

    valid = "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass($1)"
    try:
        conn = pg_driver.connect(
            store.backend.dsn,
            autocommit=True,
            scoped=False,
            settings={"statement_timeout": BUILD_TIMEOUT},
        )
    except pg_driver.Error:
        logger.warning("%s was not built; the next start tries again", name, exc_info=True)
        return False
    try:
        found = conn.execute(valid, (name,)).rows
        if found and found[0][0]:
            return True
        if found:
            conn.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
        conn.execute(statement)
        return True
    except pg_driver.Error:
        logger.warning("%s was not built; the next start tries again", name, exc_info=True)
        return False
    finally:
        conn.close()


def _pending_links(store: Any) -> None:
    marker = "reconcile_pending_v1"
    if _applied(store, marker):
        return
    store.conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_reconcile_pending "
        "ON reconcile_outbox(kb_id,source_id,seq) WHERE done_at IS NULL"
    )
    _record(store, marker)


def _graph_artifact_lookup(store: Any) -> None:
    marker = "graph_artifact_lookup_v1"
    if _applied(store, marker):
        return
    store.conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_graph_nodes_artifact "
        "ON graph_nodes(kb_id,artifact_id) WHERE artifact_id IS NOT NULL"
    )
    _record(store, marker)


def _chunks_text_hash_lookup(store: Any) -> None:
    marker = "chunks_text_hash_lookup_v1"
    if _applied(store, marker):
        return
    store.conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_text_hash ON chunks(text_hash)")
    _record(store, marker)


COMPRESSED_TEXT_COLUMNS = (("chunks", "text"), ("chunks_fts", "text"))


def _large_text_compression(store: Any) -> None:
    marker = "large_text_lz4_v1"
    if _applied(store, marker):
        return
    supported = store.rows(
        "SELECT 1 FROM pg_settings WHERE name = 'default_toast_compression' "
        "AND 'lz4' = ANY(enumvals)"
    )
    if supported:
        for table, column in COMPRESSED_TEXT_COLUMNS:
            if column in store.backend.table_columns(table):
                store.conn.execute(f"ALTER TABLE {table} ALTER COLUMN {column} SET COMPRESSION lz4")
    _record(store, marker)
