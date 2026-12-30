from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pheasant.persistence.label_index import EDGE_SOURCE_INDEX, FUNCTION, LABEL_INDEX

HIERARCHY_EDGE_TYPE = "contains"
EDGE_TYPE_INDEX = "idx_graph_edges_type"
BACKGROUND_INDEXES = {
    EDGE_TYPE_INDEX: "graph_edges(kb_id, type)",
    EDGE_SOURCE_INDEX: "graph_edges(kb_id, source_id)",
    LABEL_INDEX: f"graph_nodes USING gin (public.{FUNCTION}(label))",
}


def migrate_derived_indexes(store: Any) -> None:
    from pheasant.persistence import corrections, label_index, team_schema, usage_ledger

    usage_ledger.protect(store)
    team_schema.protect(store)
    corrections.protect(store)
    _artifact_terms_node_lookup(store)
    _graph_edges_hierarchy(store)
    _graph_artifact_lookup(store)
    _pending_links(store)
    _source_mutation_lookup(store)
    _chunks_text_hash_lookup(store)
    _large_text_compression(store)
    label_index.install(store)
    from pheasant.persistence import connection_columns, finding_columns, workspace_rls
    from pheasant.persistence.node_index_schema import NODE_INDEXES, POSTGRES_SCHEMA

    if not _present(store, NODE_INDEXES):
        store.conn.executescript(POSTGRES_SCHEMA)
        store.conn.commit()
    connection_columns.migrate(store)
    finding_columns.migrate(store)
    workspace_rls.migrate(store)
    from pheasant.persistence import private_scope

    private_scope.migrate(store)
    from pheasant.persistence import document_history

    document_history.migrate(store)


def _present(store: Any, relations: tuple[str, ...]) -> bool:
    row = store.rows(
        "SELECT bool_and(to_regclass(name) IS NOT NULL) AS ok FROM unnest(?::text[]) AS name",
        (list(relations),),
    )
    return bool(row and row[0]["ok"])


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
