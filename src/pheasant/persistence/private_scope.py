from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import cache_key, workspace_scope
from pheasant.persistence.workspace_scope import PRINCIPAL_SETTING, SYSTEM_SETTING

POLICY = "pheasant_private"
BASE_POLICY = "pheasant_private_base"
COLUMN = "private_owner"
EXTRA_TABLES: dict[str, str] = {"graph_nodes_fts": "source_id"}
METADATA_ONLY: dict[str, str] = {
    "knowledge_base_lifecycle": "name, owner, visibility, created_at",
    "knowledge_bases": "name and description",
    "private_scopes": "which sources and folders are private, and their owner",
    "person_defaults": "each person's default knowledge base",
    "sync_fingerprints": "a digest per source",
    "sync_event_days": "runs per source per day",
    "receipt_ledger": "submission receipts: ids, dispositions and paths",
    "removed_sources": "names of removed sources",
    "source_leases": "lease rows per source",
    "index_tasks": "queued task ids",
    "artifact_outbox": "pending report projections",
    "embeddings_meta": "embedding model per chunk id",
    "pack_versions": "exported packs: digests, counts and file names",
    "pack_signers": "publisher keys a workspace trusts",
    "pack_keys": "the region's own pack keys, sealed",
    "opened_packs": "which pack a knowledge base was opened from",
    "pack_approvals": "which sources may travel with whom",
    "pack_series": "which knowledge bases are published, and their version",
    "pack_releases": "digests and sizes of published versions",
    "pack_redactions": "hashes naming withdrawn documents",
    "pack_held": "which versions of a pack are kept here",
    "pack_flags": "which saved item cites a passage that changed",
    "pack_handovers": "public signing keys and what replaced them",
    "served_grants": "who may question which knowledge base, and its limits",
    "served_links": "the name a served knowledge base has where it is asked",
    "served_tickets": "random citation tickets per passage id",
    "served_releases": "hashes of the passages a company received",
    "served_warnings": "when an owner was told of a limit",
    "served_minutes": "questions per minute",
    "served_crossings": "one row per served question: a hash unless both sides keep words",
    "source_guides": "per-source guides, stored only when shared",
    "document_stewardship": "who added a document",
    "document_contributions": "who added a document",
    "reliance": "which saved item, finding or brief cites a document",
    "steward_suggestions": "suggested stewards",
    "pending_links": "link work owed",
    "reconcile_outbox": "link work owed",
    "partition_epoch": "partition ownership",
    "artifact_receipts": "operation receipts: ids and states",
    "ingest_receipts": "submission receipts: ids and states",
    "artifact_source_migrations": "the original definition of an adopted source",
    "artifact_publications": "publication pointers to versions",
    "artifact_watchers": "who watches which artifact",
    "watch_notices": "notice rows: titles and reasons",
    "guard_decisions": "content guard decisions: detectors and actions",
    "guard_findings": "content guard findings: salted hashes, never values",
    "question_routes": "routing decisions per question id",
    "gtm_catalog_activity": "GTM research progress for public company sites",
    "gtm_catalog_companies": "GTM catalog entries for public company sites",
    "gtm_catalog_costs": "GTM research cost totals",
    "gtm_catalog_passes": "GTM research passes",
    "gtm_catalog_publications": "GTM publication pointers",
    "gtm_collection_state": "GTM collection checkpoints",
    "gtm_observations": "GTM observations of public company sites",
}
ARTIFACT_TABLES: tuple[str, ...] = (
    "answer_verifications",
    "artifact_versions",
    "watch_changes",
)
RETIRED_ARTIFACT_TABLES: tuple[str, ...] = (
    "question_companion_conflicts",
    "question_companion_history",
    "question_companion_lineages",
    "question_companion_progress",
    "question_companions",
)
ARTIFACT_SOURCE = (
    "CASE WHEN left({row}artifact_id, 5) = 'file:' THEN split_part({row}artifact_id, ':', 2) END"
)
NOT_YET_POLICIED: dict[str, str] = {}
_CACHE: dict[int, tuple[float, bool]] = {}
_TTL = 5.0


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _columns(store: Any, table: str) -> set[str]:
    return set(store.backend.table_columns(table))


def scoped_tables(store: Any) -> dict[str, tuple[str, str | None]]:
    from pheasant.persistence import workspace_rls

    out: dict[str, tuple[str, str | None]] = {}
    for table, (column, _kb) in workspace_rls.SOURCE_SCOPED.items():
        out[table] = (column, None)
    out[workspace_rls.PARTITIONED] = ("source_id", None)
    out.update({table: (column, None) for table, column in EXTRA_TABLES.items()})
    out.update({table: (column, None) for table, column in extension_tables().items()})
    out.update(
        {
            table: (ARTIFACT_SOURCE.format(row=""), "artifact_id")
            for table in (*ARTIFACT_TABLES, *RETIRED_ARTIFACT_TABLES)
        }
    )
    for table, (column, _art) in list(out.items()):
        existing = _columns(store, table)
        if not existing:
            out.pop(table)
            continue
        if table == "artifacts":
            out[table] = (column, "id")
        elif "artifact_id" in existing:
            out[table] = (column, "artifact_id")
    return out


def migrate(store: Any) -> None:
    with workspace_scope.pool(), workspace_scope.system():
        tables = scoped_tables(store)
        for table in tables:
            if COLUMN not in _columns(store, table):
                store.conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {COLUMN} TEXT")
        store.conn.commit()
        if not workspace_scope.REGION.enforced:
            _drop(store, tables)
            return
        _functions(store)
        for table, (source_column, artifact_column) in tables.items():
            _trigger(store, table, source_column, artifact_column)
            for target in [table, *_partitions(store, table)]:
                _policy(store, target, base=_needs_base(table))
            store.conn.commit()


def _partitions(store: Any, table: str) -> list[str]:
    return [
        str(row["name"])
        for row in store.rows(
            "SELECT c.relname AS name FROM pg_inherits i JOIN pg_class c ON c.oid=i.inhrelid "
            "WHERE i.inhparent = to_regclass(?)",
            (table,),
        )
    ]


def _functions(store: Any) -> None:
    store.conn.execute(
        "CREATE OR REPLACE FUNCTION pheasant_private_owner_of(src text, art text) RETURNS text "
        "LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$ "
        "SELECT coalesce((SELECT p.owner_principal FROM private_scopes p "
        "WHERE p.source_id = src AND (p.path_prefix = '' OR (art IS NOT NULL AND "
        "left(art, length('file:' || src || ':' || p.path_prefix)) = "
        "'file:' || src || ':' || p.path_prefix)) "
        "ORDER BY length(p.path_prefix) LIMIT 1), "
        "(SELECT lower(l.owner) FROM knowledge_base_lifecycle l "
        "WHERE l.visibility = 'private' AND position('~' in coalesce(src, '')) > 0 "
        "AND l.kb_id = split_part(src, '~', 1) LIMIT 1)) $$"
    )


def extension_tables() -> dict[str, str]:
    from pheasant.extensions import installed_extensions

    return {
        table: column
        for extension in installed_extensions()
        for table, column in extension.private_tables.items()
    }


def _needs_base(table: str) -> bool:
    return (
        table in EXTRA_TABLES
        or table in ARTIFACT_TABLES
        or table in RETIRED_ARTIFACT_TABLES
        or table in extension_tables()
    )


def _fill_name(source_column: str, artifact_column: str | None) -> str:
    if source_column.startswith("CASE"):
        return "pheasant_private_fill_artifact_only"
    return f"pheasant_private_fill_{source_column}_{artifact_column or 'none'}"


def _trigger(store: Any, table: str, source_column: str, artifact_column: str | None) -> None:
    name = _fill_name(source_column, artifact_column)
    source = (
        ARTIFACT_SOURCE.format(row="NEW.")
        if source_column.startswith("CASE")
        else f"NEW.{source_column}"
    )
    artifact = f"NEW.{artifact_column}" if artifact_column else "NULL"
    store.conn.execute(
        f"CREATE OR REPLACE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        f"IF NEW.{COLUMN} IS NULL THEN NEW.{COLUMN} := "
        f"pheasant_private_owner_of({source}, {artifact}); END IF; "
        "RETURN NEW; END $$"
    )
    present = store.rows(
        "SELECT tgfoid::regproc::text AS fn FROM pg_trigger "
        "WHERE tgrelid = to_regclass(?) AND tgname = 'pheasant_private_fill'",
        (table,),
    )
    if present and str(present[0]["fn"]) == name:
        return
    store.conn.execute(
        f"CREATE OR REPLACE TRIGGER pheasant_private_fill BEFORE INSERT ON {table} "
        f"FOR EACH ROW EXECUTE FUNCTION {name}()"
    )


def expression() -> str:
    return (
        f"({COLUMN} IS NULL OR {COLUMN} = lower(current_setting('{PRINCIPAL_SETTING}', true)) "
        f"OR current_setting('{SYSTEM_SETTING}', true) = 'on')"
    )


def _policy(store: Any, table: str, *, base: bool) -> None:
    flags = store.rows(
        "SELECT relrowsecurity AS enabled, relforcerowsecurity AS forced FROM pg_class "
        "WHERE oid = to_regclass(?)",
        (table,),
    )
    if not flags or not flags[0]["enabled"]:
        store.conn.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    if not flags or not flags[0]["forced"]:
        store.conn.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    present = {
        str(row["policyname"])
        for row in store.rows(
            "SELECT policyname FROM pg_policies WHERE schemaname = current_schema() "
            "AND tablename = ?",
            (table,),
        )
    }
    if base and BASE_POLICY not in present:
        store.conn.execute(f"CREATE POLICY {BASE_POLICY} ON {table} USING (true) WITH CHECK (true)")
    if POLICY not in present:
        store.conn.execute(
            f"CREATE POLICY {POLICY} ON {table} AS RESTRICTIVE "
            f"USING {expression()} WITH CHECK {expression()}"
        )


def police(store: Any, table: str) -> None:
    if COLUMN in _columns(store, table):
        _policy(store, table, base=False)


def _drop(store: Any, tables: dict[str, tuple[str, str | None]]) -> None:
    held = store.rows(
        "SELECT 1 AS x FROM pg_policies WHERE policyname IN (?, ?) UNION ALL "
        "SELECT 1 AS x FROM pg_trigger WHERE tgname = 'pheasant_private_fill' LIMIT 1",
        (POLICY, BASE_POLICY),
    )
    if not held:
        return
    for table in tables:
        for target in [table, *_partitions(store, table)]:
            store.conn.execute(f"DROP POLICY IF EXISTS {POLICY} ON {target}")
            if _needs_base(table):
                store.conn.execute(f"DROP POLICY IF EXISTS {BASE_POLICY} ON {target}")
                store.conn.execute(f"ALTER TABLE {target} NO FORCE ROW LEVEL SECURITY")
                store.conn.execute(f"ALTER TABLE {target} DISABLE ROW LEVEL SECURITY")
        store.conn.execute(f"DROP TRIGGER IF EXISTS pheasant_private_fill ON {table}")
    store.conn.commit()


def enforced() -> bool:
    return workspace_scope.REGION.enforced


def active(state: Any) -> bool:
    if not enforced() or state is None:
        return False
    key = cache_key.of(state)
    cached = _CACHE.get(key)
    now = time.monotonic()
    if cached and now - cached[0] < _TTL:
        return cached[1]
    with workspace_scope.system():
        rows = state.rows(
            "SELECT 1 AS x FROM private_scopes UNION ALL SELECT 1 AS x FROM "
            "knowledge_base_lifecycle WHERE visibility = 'private' LIMIT 1"
        )
    value = bool(rows)
    _CACHE[key] = (now, value)
    return value


def invalidate() -> None:
    _CACHE.clear()


def mark(
    state: Any,
    *,
    kb_id: str,
    source_id: str,
    path_prefix: str,
    owner: str,
) -> None:
    with workspace_scope.pool(), workspace_scope.system():
        state.execute(
            "INSERT INTO private_scopes(kb_id, source_id, path_prefix, owner_principal, "
            "created_at) VALUES(?,?,?,?,?) ON CONFLICT(source_id, path_prefix) DO UPDATE "
            "SET owner_principal=excluded.owner_principal, kb_id=excluded.kb_id",
            (kb_id, source_id, path_prefix, owner.lower(), _now()),
        )
    invalidate()


def unmark(state: Any, *, source_id: str, path_prefix: str) -> bool:
    with workspace_scope.pool(), workspace_scope.system():
        found = state.rows(
            "SELECT 1 AS x FROM private_scopes WHERE source_id=? AND path_prefix=?",
            (source_id, path_prefix),
        )
        state.execute(
            "DELETE FROM private_scopes WHERE source_id=? AND path_prefix=?",
            (source_id, path_prefix),
        )
    invalidate()
    return bool(found)


def marks(state: Any, kb_id: str | None = None) -> list[dict[str, Any]]:
    with workspace_scope.system():
        if kb_id is None:
            return state.rows("SELECT * FROM private_scopes ORDER BY source_id, path_prefix")
        return state.rows(
            "SELECT * FROM private_scopes WHERE kb_id=? ORDER BY source_id, path_prefix",
            (kb_id,),
        )


def restamp(
    store: Any,
    *,
    source_ids: list[str],
    batch: int = 5000,
) -> int:
    if not source_ids or not enforced():
        return 0
    touched = 0
    with workspace_scope.pool(), workspace_scope.system():
        tables = scoped_tables(store)
        for table, (source_column, artifact_column) in tables.items():
            artifact = artifact_column or "NULL"
            key = "(tableoid, ctid)"
            clause, params = store.dialect.in_clause(source_column, list(source_ids))
            while True:
                count = store.conn.execute(
                    f"UPDATE {table} SET {COLUMN} = pheasant_private_owner_of("
                    f"{source_column}, {artifact}) WHERE {key} IN "
                    f"(SELECT tableoid, ctid FROM {table} "
                    f"WHERE {clause} AND {COLUMN} IS DISTINCT FROM "
                    f"pheasant_private_owner_of({source_column}, {artifact}) LIMIT {int(batch)})",
                    params,
                ).rowcount
                store.conn.commit()
                touched += int(count or 0)
                if not count or count < batch:
                    break
    return touched


def visible_artifacts(state: Any, artifact_ids: list[str]) -> set[str]:
    out: set[str] = set()
    for start in range(0, len(artifact_ids), 500):
        part = artifact_ids[start : start + 500]
        clause, params = state.dialect.in_clause("id", part)
        out.update(
            str(r["id"]) for r in state.rows(f"SELECT id FROM artifacts WHERE {clause}", params)
        )
    return out


def hidden_artifacts(state: Any, artifact_ids: list[str]) -> set[str]:
    if not artifact_ids or not workspace_scope.is_request() or not active(state):
        return set()
    wanted = sorted(set(artifact_ids))
    return set(wanted) - visible_artifacts(state, wanted)


def holds_private(state: Any, source_id: str) -> bool:
    if not active(state):
        return False
    rows = state.rows(
        "SELECT 1 AS x FROM private_scopes WHERE source_id=? UNION ALL "
        "SELECT 1 AS x WHERE pheasant_private_owner_of(?, NULL) IS NOT NULL LIMIT 1",
        (source_id, source_id),
    )
    return bool(rows)


def private_sources(state: Any, source_ids: list[str]) -> set[str]:
    if not source_ids or not active(state):
        return set()
    rows = state.rows(
        "SELECT asked.source_id AS id FROM unnest(?::text[]) AS asked(source_id) WHERE EXISTS ("
        "SELECT 1 FROM private_scopes p WHERE p.source_id = asked.source_id) "
        "OR pheasant_private_owner_of(asked.source_id, NULL) IS NOT NULL",
        (list(source_ids),),
    )
    return {str(row["id"]) for row in rows}


def hidden_sources_possible() -> bool:
    return workspace_scope.is_request()


def admits_source(state: Any, source_id: str) -> bool:
    if not workspace_scope.is_request() or not active(state):
        return True
    principal = workspace_scope.request_principal() or ""
    rows = state.rows("SELECT pheasant_private_owner_of(?, NULL) AS owner", (source_id,))
    owner = str(rows[0]["owner"] or "") if rows else ""
    return not owner or owner == principal
