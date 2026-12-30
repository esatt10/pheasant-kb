from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import prewarm, workspace_scope
from pheasant.persistence.workspace_scope import APP_ROLE, READ_SETTING, WRITE_SETTING

logger = logging.getLogger(__name__)

WORKSPACES_SCHEMA = """\
CREATE TABLE IF NOT EXISTS workspaces (
  workspace_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  tenant_id TEXT UNIQUE,
  home_kb TEXT,
  unit TEXT,
  status TEXT NOT NULL DEFAULT 'active',
  is_default BIGINT NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  created_by TEXT
)
"""

SOURCE_SCOPED: dict[str, tuple[str, bool]] = {
    "sources": ("name", False),
    "artifacts": ("source_id", True),
    "chunks": ("source_id", True),
    "document_versions": ("source_id", True),
    "chunk_versions": ("source_id", True),
    "symbols": ("source_id", True),
    "artifact_terms": ("source_id", True),
    "memory_records": ("source_id", True),
    "archived_documents": ("source_id", True),
    "source_checkpoints": ("source_id", True),
    "graph_nodes": ("source_id", False),
    "graph_edges": ("source_id", False),
    "document_timings": ("source_id", False),
    "sync_events": ("source_id", True),
    "sync_runs": ("source_id", True),
    "sync_requests": ("source_id", True),
    "source_watermark": ("source_id", False),
    "source_audit_events": ("source_id", False),
    "change_events": ("source_id", True),
    "reliance": ("source_id", True),
    "corrections": ("source_id", True),
    "document_uses": ("source_id", True),
    "document_use_daily": ("source_id", True),
    "answer_web_pages": ("source_id", True),
    "wiki_pages": ("source_id", True),
    "wiki_work": ("source_id", True),
    "media_jobs": ("source_id", True),
    "media_sources": ("source_id", True),
    "media_links": ("source_id", True),
    "media_link_notes": ("source_id", True),
    "page_videos": ("source_id", True),
    "page_videos_looked": ("source_id", True),
    "chunk_places": ("source_id", True),
}
WRITER_SCOPED: dict[str, bool] = {"connections": True, "idp_groups": True}
KEY_SCOPED: dict[str, str] = {"region_settings": "kb_id"}
UNPOLICIED_SCOPED: dict[str, str] = {"graph_nodes_fts": "source_id"}

STAMPED: tuple[str, ...] = ("audit_events",)
PARTITIONED = "chunks_fts"
DEFAULT_PARTITION = "chunks_fts_w_default"
POLICY = "pheasant_workspace"
_MOVED = "chunk_id, source_id, artifact_id, title, path, heading_path, text, workspace_id, kb_id"
CONVERTED_MARKER = "chunks_fts_partitioned_v1"
COLUMNS_MARKER = "workspace_columns_v1"


def policied_tables() -> list[str]:
    return [*SOURCE_SCOPED, *WRITER_SCOPED, *KEY_SCOPED, *STAMPED, PARTITIONED]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _literal(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _applied(store: Any, marker: str) -> bool:
    return bool(store.rows("SELECT value FROM pheasant_schema_meta WHERE key=?", (marker,)))


def _record(store: Any, marker: str) -> None:
    store.conn.execute(
        "INSERT INTO pheasant_schema_meta(key, value, updated_at) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (marker, "1", _now()),
    )
    store.conn.commit()


def _columns(store: Any, table: str) -> set[str]:
    return set(store.backend.table_columns(table))


def _relkind(store: Any, table: str) -> str | None:
    rows = store.rows(
        "SELECT c.relkind AS kind FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
        "WHERE n.nspname = current_schema() AND c.relname = ?",
        (table,),
    )
    return str(rows[0]["kind"]) if rows else None


def default_workspace() -> str:
    return workspace_scope.REGION.default_workspace or "default"


def migrate(store: Any) -> None:
    with workspace_scope.pool(), workspace_scope.system():
        _migrate(store)


def _migrate(store: Any) -> None:
    conn = store.conn
    conn.execute(WORKSPACES_SCHEMA)
    lifecycle = _columns(store, "knowledge_base_lifecycle")
    if lifecycle and "workspace_id" not in lifecycle:
        conn.execute("ALTER TABLE knowledge_base_lifecycle ADD COLUMN workspace_id TEXT")
    grants = _columns(store, "access_grants")
    if grants and "workspace_id" not in grants:
        conn.execute("ALTER TABLE access_grants ADD COLUMN workspace_id TEXT")
    conn.commit()
    _ensure_default(store)
    marker = _definitions_marker(store)
    if not _applied(store, marker):
        _functions(store)
        _scope_columns(store)
        _triggers(store)
        _record(store, marker)
    _stamped(store)
    _partition(store)
    ensure_partitions(store)
    _partition_defaults(store)
    _row_security(store, workspace_scope.REGION.enforced)
    conn.commit()


def _stamped(store: Any) -> None:
    for table in STAMPED:
        columns = _columns(store, table)
        if columns and "workspace_id" not in columns:
            store.conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS workspace_id TEXT")
            store.conn.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{table}_workspace ON {table}(workspace_id, id)"
            )
            store.conn.commit()


DEFINITIONS_REVISION = "1"


def _definitions_marker(store: Any) -> str:
    tables = sorted(
        table
        for table in (*SOURCE_SCOPED, *WRITER_SCOPED, *KEY_SCOPED, *UNPOLICIED_SCOPED)
        if _columns(store, table)
    )
    digest = hashlib.sha256(
        "|".join([DEFINITIONS_REVISION, default_workspace(), *tables]).encode("utf-8")
    ).hexdigest()
    return f"workspace_rls_definitions_{digest[:16]}"


def _column_default(store: Any, table: str, column: str) -> str:
    found = store.rows(
        "SELECT pg_get_expr(d.adbin, d.adrelid) AS expr FROM pg_attrdef d "
        "JOIN pg_attribute a ON a.attrelid = d.adrelid AND a.attnum = d.adnum "
        "WHERE d.adrelid = to_regclass(?) AND a.attname = ?",
        (table, column),
    )
    return str(found[0]["expr"] or "") if found else ""


def _partition_defaults(store: Any) -> None:
    if _relkind(store, PARTITIONED) != "p":
        return
    changed = False
    if "pheasant_writer_workspace" not in _column_default(store, PARTITIONED, "workspace_id"):
        store.conn.execute(
            f"ALTER TABLE {PARTITIONED} ALTER COLUMN workspace_id "
            "SET DEFAULT pheasant_writer_workspace()"
        )
        changed = True
    if workspace_scope.KB_SETTING not in _column_default(store, PARTITIONED, "kb_id"):
        store.conn.execute(
            f"ALTER TABLE {PARTITIONED} ALTER COLUMN kb_id "
            f"SET DEFAULT nullif(current_setting('{workspace_scope.KB_SETTING}', true), '')"
        )
        changed = True
    if changed:
        store.conn.commit()


def _ensure_default(store: Any) -> None:
    default = default_workspace()
    store.conn.execute(
        "INSERT INTO workspaces(workspace_id, name, home_kb, status, is_default, created_at) "
        "VALUES(?,?,?,'active',1,?) ON CONFLICT(workspace_id) DO UPDATE SET is_default=1",
        (default, default, workspace_scope.REGION.default_kb or default, _now()),
    )
    store.conn.execute(
        "UPDATE workspaces SET is_default=0 WHERE is_default=1 AND workspace_id<>?", (default,)
    )
    store.conn.commit()


def _functions(store: Any) -> None:
    conn = store.conn
    conn.execute(
        "CREATE OR REPLACE FUNCTION pheasant_default_workspace() RETURNS text "
        "LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$ "
        "SELECT coalesce((SELECT workspace_id FROM workspaces WHERE is_default = 1 "
        "ORDER BY workspace_id LIMIT 1), 'default') $$"
    )
    conn.execute(
        "CREATE OR REPLACE FUNCTION pheasant_workspace_of_kb(kb text) RETURNS text "
        "LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$ "
        "SELECT coalesce((SELECT workspace_id FROM knowledge_base_lifecycle "
        "WHERE kb_id = kb AND workspace_id IS NOT NULL), "
        "(SELECT workspace_id FROM workspaces WHERE workspace_id = kb), "
        "pheasant_default_workspace()) $$"
    )
    conn.execute(
        "CREATE OR REPLACE FUNCTION pheasant_kb_of_source(src text) RETURNS text "
        "LANGUAGE sql STABLE AS $$ SELECT CASE WHEN position('~' in coalesce(src, '')) > 0 "
        "THEN split_part(src, '~', 1) ELSE pheasant_default_workspace() END $$"
    )
    conn.execute(
        "CREATE OR REPLACE FUNCTION pheasant_workspace_of_source(src text) RETURNS text "
        "LANGUAGE sql STABLE AS $$ SELECT CASE WHEN src IS NULL OR src = '' "
        f"THEN coalesce(nullif(current_setting('{WRITE_SETTING}', true), ''), "
        "pheasant_default_workspace()) WHEN position('~' in src) > 0 "
        "THEN pheasant_workspace_of_kb(split_part(src, '~', 1)) "
        "ELSE pheasant_default_workspace() END $$"
    )
    conn.execute(
        "CREATE OR REPLACE FUNCTION pheasant_writer_workspace() RETURNS text "
        "LANGUAGE sql STABLE AS $$ SELECT coalesce(nullif(current_setting("
        f"'{WRITE_SETTING}', true), ''), pheasant_default_workspace()) $$"
    )
    conn.commit()


def _add_column(store: Any, table: str, column: str, default: str) -> None:
    store.conn.execute(
        f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} TEXT DEFAULT {_literal(default)}"
    )
    store.conn.execute(f"ALTER TABLE {table} ALTER COLUMN {column} DROP DEFAULT")


def _scope_columns(store: Any) -> None:
    default = default_workspace()
    default_kb = workspace_scope.REGION.default_kb or default
    tables: dict[str, tuple[str | None, bool]] = {
        **SOURCE_SCOPED,
        **{name: (None, kb) for name, kb in WRITER_SCOPED.items()},
        **{name: (column, False) for name, column in KEY_SCOPED.items()},
        **{name: (column, False) for name, column in UNPOLICIED_SCOPED.items()},
    }
    for table, (column, with_kb) in tables.items():
        existing = _columns(store, table)
        if not existing:
            continue
        if "workspace_id" not in existing:
            _add_column(store, table, "workspace_id", default)
            if column and column in existing:
                store.conn.execute(
                    f"UPDATE {table} SET workspace_id = pheasant_workspace_of_source({column}) "
                    f"WHERE position('~' in coalesce({column}, '')) > 0"
                )
        if with_kb and "kb_id" not in existing:
            _add_column(store, table, "kb_id", default_kb)
            if column and column in existing:
                store.conn.execute(
                    f"UPDATE {table} SET kb_id = pheasant_kb_of_source({column}) "
                    f"WHERE position('~' in coalesce({column}, '')) > 0"
                )
        store.conn.commit()
    _connections_key(store)


def _connections_key(store: Any) -> None:
    rows = store.rows(
        "SELECT pg_get_constraintdef(oid) AS def FROM pg_constraint "
        "WHERE conrelid = 'connections'::regclass AND contype = 'p'"
    )
    if rows and "workspace_id" in str(rows[0]["def"]):
        return
    store.conn.execute(
        "UPDATE connections SET workspace_id = pheasant_default_workspace() "
        "WHERE workspace_id IS NULL"
    )
    store.conn.execute("ALTER TABLE connections ALTER COLUMN workspace_id SET NOT NULL")
    store.conn.execute("ALTER TABLE connections DROP CONSTRAINT IF EXISTS connections_pkey")
    store.conn.execute("ALTER TABLE connections ADD PRIMARY KEY (workspace_id, name)")
    store.conn.commit()


def _fill_function(name: str, workspace: str, kb: str | None) -> str:
    kb_line = f"IF NEW.kb_id IS NULL THEN NEW.kb_id := {kb}; END IF; " if kb else ""
    return (
        f"CREATE OR REPLACE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        f"IF NEW.workspace_id IS NULL THEN NEW.workspace_id := {workspace}; END IF; "
        f"{kb_line}RETURN NEW; END $$"
    )


def _trigger(store: Any, table: str, function: str) -> None:
    store.conn.execute(
        f"CREATE OR REPLACE TRIGGER pheasant_scope_fill BEFORE INSERT ON {table} "
        f"FOR EACH ROW EXECUTE FUNCTION {function}()"
    )


def _triggers(store: Any) -> None:
    for table, (column, with_kb) in SOURCE_SCOPED.items():
        if not _columns(store, table):
            continue
        name = f"pheasant_fill_{column}{'_kb' if with_kb else ''}"
        store.conn.execute(
            _fill_function(
                name,
                f"pheasant_workspace_of_source(NEW.{column})",
                f"pheasant_kb_of_source(NEW.{column})" if with_kb else None,
            )
        )
        _trigger(store, table, name)
    for table, column in UNPOLICIED_SCOPED.items():
        if _columns(store, table):
            name = f"pheasant_fill_{column}"
            store.conn.execute(
                _fill_function(name, f"pheasant_workspace_of_source(NEW.{column})", None)
            )
            _trigger(store, table, name)
    store.conn.execute(
        _fill_function(
            "pheasant_fill_writer_kb",
            "pheasant_writer_workspace()",
            f"coalesce(nullif(current_setting('{workspace_scope.KB_SETTING}', true), ''), "
            "pheasant_default_workspace())",
        )
    )
    for table in WRITER_SCOPED:
        if _columns(store, table):
            _trigger(store, table, "pheasant_fill_writer_kb")
    for table, column in KEY_SCOPED.items():
        if _columns(store, table):
            name = f"pheasant_fill_key_{column}"
            store.conn.execute(
                _fill_function(name, f"pheasant_workspace_of_kb(NEW.{column})", None)
            )
            _trigger(store, table, name)
    store.conn.commit()


def _partition(store: Any) -> None:
    kind = _relkind(store, PARTITIONED)
    if kind is None or kind == "p":
        return
    default = default_workspace()
    target = workspace_scope.partition_table(default)
    conn = store.conn
    logger.info("Partitioning %s by workspace: existing rows become %s", PARTITIONED, target)
    indexes = store.rows(
        "SELECT indexname FROM pg_indexes WHERE schemaname = current_schema() AND tablename = ?",
        (PARTITIONED,),
    )
    columns = _columns(store, PARTITIONED)
    if "workspace_id" not in columns:
        _add_column(store, PARTITIONED, "workspace_id", default)
    if "kb_id" not in columns:
        _add_column(store, PARTITIONED, "kb_id", workspace_scope.REGION.default_kb or default)
    conn.execute(f"ALTER TABLE {PARTITIONED} ALTER COLUMN workspace_id SET NOT NULL")
    conn.execute(f"ALTER TABLE {PARTITIONED} DROP CONSTRAINT IF EXISTS chunks_fts_pkey")
    conn.execute(f"ALTER TABLE {PARTITIONED} ADD PRIMARY KEY (workspace_id, chunk_id)")
    conn.execute(f"ALTER TABLE {PARTITIONED} RENAME TO {target}")
    for row in indexes:
        old = str(row["indexname"])
        if old == "chunks_fts_pkey":
            continue
        conn.execute(f"ALTER INDEX IF EXISTS {old} RENAME TO {old}_{target[-12:]}")
    conn.execute(
        f"ALTER TABLE {target} ADD CONSTRAINT {target}_ws "
        f"CHECK (workspace_id = {_literal(default)})"
    )
    conn.execute(partitioned_parent_ddl())
    conn.execute(
        f"ALTER TABLE {PARTITIONED} ATTACH PARTITION {target} FOR VALUES IN ({_literal(default)})"
    )
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {DEFAULT_PARTITION} PARTITION OF {PARTITIONED} DEFAULT"
    )
    for statement in parent_index_ddl():
        conn.execute(statement)
    if _compression(store, target) == "l":
        conn.execute(f"ALTER TABLE {PARTITIONED} ALTER COLUMN text SET COMPRESSION lz4")
    conn.commit()
    _record(store, CONVERTED_MARKER)


def _compression(store: Any, table: str) -> str:
    found = store.rows(
        "SELECT a.attcompression AS method FROM pg_attribute a JOIN pg_class c "
        "ON c.oid = a.attrelid WHERE c.relname = ? AND a.attname = 'text' "
        "AND c.relnamespace = to_regnamespace(current_schema())",
        (table,),
    )
    return str(found[0]["method"] or "") if found else ""


def partitioned_parent_ddl() -> str:
    return """\
CREATE TABLE IF NOT EXISTS chunks_fts (
  chunk_id TEXT NOT NULL,
  source_id TEXT,
  artifact_id TEXT,
  title TEXT,
  path TEXT,
  heading_path TEXT,
  text TEXT,
  search_vector tsvector GENERATED ALWAYS AS (
    setweight(to_tsvector('simple',
      regexp_replace(coalesce(title, ''), '[^a-zA-Z0-9]+', ' ', 'g')), 'A') ||
    setweight(to_tsvector('simple',
      regexp_replace(coalesce(path, ''), '[^a-zA-Z0-9]+', ' ', 'g')), 'B') ||
    setweight(to_tsvector('simple',
      regexp_replace(coalesce(heading_path, ''), '[^a-zA-Z0-9]+', ' ', 'g')), 'C') ||
    setweight(to_tsvector('simple',
      regexp_replace(coalesce(text, ''), '[^a-zA-Z0-9]+', ' ', 'g')), 'D')
  ) STORED,
  workspace_id TEXT NOT NULL,
  kb_id TEXT,
  PRIMARY KEY (workspace_id, chunk_id)
) PARTITION BY LIST (workspace_id)"""


def parent_index_ddl() -> list[str]:
    return [
        "CREATE INDEX IF NOT EXISTS idx_chunks_fts_vector ON chunks_fts USING GIN (search_vector)",
        "CREATE INDEX IF NOT EXISTS idx_chunks_fts_artifact ON chunks_fts(artifact_id)",
        "CREATE INDEX IF NOT EXISTS idx_chunks_fts_source ON chunks_fts(source_id)",
        "CREATE INDEX IF NOT EXISTS idx_chunks_fts_chunk ON chunks_fts(chunk_id)",
    ]


def workspace_ids(store: Any) -> list[str]:
    return [str(row["workspace_id"]) for row in store.rows("SELECT workspace_id FROM workspaces")]


def _partition_missing(workspace: str) -> str:
    return (
        f"Company {workspace} has no place in the word index yet, and this process may not change "
        f"the database. Run `python -m pheasant.deployment.database add-company {workspace}` with "
        "the migration login, then try again."
    )


def require_partition(store: Any, workspace: str) -> None:
    from pheasant.persistence import schema_check

    if schema_check.managed(store) or _relkind(store, PARTITIONED) != "p":
        return
    if not schema_check.have(store, workspace_scope.partition_table(workspace)):
        raise schema_check.PartitionMissing(_partition_missing(workspace))


def ensure_partitions(store: Any, workspaces: list[str] | None = None) -> list[str]:
    if _relkind(store, PARTITIONED) != "p":
        return []
    made: list[str] = []
    from pheasant.persistence import schema_check

    may_create = schema_check.managed(store)
    with workspace_scope.pool(), workspace_scope.system():
        existing = {
            str(row["name"])
            for row in store.rows(
                "SELECT c.relname AS name FROM pg_inherits i JOIN pg_class c ON c.oid=i.inhrelid "
                "WHERE i.inhparent = 'chunks_fts'::regclass"
            )
        }
        if DEFAULT_PARTITION not in existing:
            store.conn.execute(
                f"CREATE TABLE IF NOT EXISTS {DEFAULT_PARTITION} PARTITION OF {PARTITIONED} DEFAULT"
            )
            made.append(DEFAULT_PARTITION)
        for workspace in workspaces if workspaces is not None else workspace_ids(store):
            table = workspace_scope.partition_table(workspace)
            if table in existing:
                continue
            if not may_create:
                raise schema_check.PartitionMissing(_partition_missing(workspace))
            moved = store.rows(
                f"SELECT count(*) AS n FROM {DEFAULT_PARTITION} WHERE workspace_id = ?",
                (workspace,),
            )
            if moved and int(moved[0]["n"]):
                store.conn.execute(
                    f"CREATE TEMP TABLE pheasant_moving ON COMMIT DROP AS SELECT {_MOVED} "
                    f"FROM {DEFAULT_PARTITION} WHERE workspace_id = ?",
                    (workspace,),
                )
                store.conn.execute(
                    f"DELETE FROM {DEFAULT_PARTITION} WHERE workspace_id = ?", (workspace,)
                )
            store.conn.execute(
                f"CREATE TABLE IF NOT EXISTS {table} PARTITION OF {PARTITIONED} "
                f"FOR VALUES IN ({_literal(workspace)})"
            )
            if moved and int(moved[0]["n"]):
                store.conn.execute(
                    f"INSERT INTO {PARTITIONED}({_MOVED}) SELECT {_MOVED} FROM pheasant_moving"
                )
            store.conn.commit()
            made.append(table)
        if made and _compression(store, PARTITIONED) == "l":
            for table in made:
                store.conn.execute(f"ALTER TABLE {table} ALTER COLUMN text SET COMPRESSION lz4")
        store.conn.commit()
        if made and workspace_scope.REGION.enforced:
            from pheasant.persistence import private_scope

            for table in made:
                _policy(store, table)
                private_scope.police(store, table)
            store.conn.commit()
    return made


def workspace_of_kb(store: Any, kb_id: str, fallback: str) -> str:
    try:
        with workspace_scope.pool():
            rows = store.rows("SELECT pheasant_workspace_of_kb(?) AS w", (kb_id,))
    except Exception:
        return fallback
    return str(rows[0]["w"]) if rows and rows[0]["w"] else fallback


def partition_index(store: Any, workspace: str, parent_index: str) -> str | None:
    table = workspace_scope.partition_table(workspace)
    rows = store.rows(
        "SELECT ci.relname AS name FROM pg_inherits i "
        "JOIN pg_class ci ON ci.oid = i.inhrelid "
        "JOIN pg_index x ON x.indexrelid = ci.oid "
        "JOIN pg_class t ON t.oid = x.indrelid "
        "WHERE i.inhparent = to_regclass(?) AND t.relname = ?",
        (parent_index, table),
    )
    return str(rows[0]["name"]) if rows else None


def _policy_expression() -> str:
    return (
        f"CASE WHEN current_setting('{READ_SETTING}', true) = '*' THEN true "
        f"ELSE current_setting('{READ_SETTING}', true) = workspace_id END"
    )


def _policy(store: Any, table: str) -> None:
    flags = store.rows(
        "SELECT relrowsecurity AS enabled, relforcerowsecurity AS forced FROM pg_class "
        "WHERE oid = to_regclass(?)",
        (table,),
    )
    if not flags or not flags[0]["enabled"]:
        store.conn.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    if not flags or not flags[0]["forced"]:
        store.conn.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    present = store.rows(
        "SELECT qual, with_check FROM pg_policies WHERE schemaname = current_schema() "
        "AND tablename = ? AND policyname = ?",
        (table, POLICY),
    )
    if present and all("CASE" in str(present[0][side]) for side in ("qual", "with_check")):
        return
    expression = _policy_expression()
    verb = "ALTER" if present else "CREATE"
    store.conn.execute(
        f"{verb} POLICY {POLICY} ON {table} USING ({expression}) WITH CHECK ({expression})"
    )


def _partitions(store: Any) -> list[str]:
    if _relkind(store, PARTITIONED) != "p":
        return []
    return [
        str(row["name"])
        for row in store.rows(
            "SELECT c.relname AS name FROM pg_inherits i JOIN pg_class c ON c.oid=i.inhrelid "
            "WHERE i.inhparent = 'chunks_fts'::regclass"
        )
    ]


def _role(store: Any) -> None:
    exists = store.rows("SELECT 1 FROM pg_roles WHERE rolname = ?", (APP_ROLE,))
    if not exists:
        store.conn.execute(f"CREATE ROLE {APP_ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS")
    member = store.rows(
        "SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid "
        "JOIN pg_roles u ON u.oid = m.member WHERE r.rolname = ? AND u.rolname = current_user",
        (APP_ROLE,),
    )
    superuser = store.rows("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
    if not member and not (superuser and superuser[0]["rolsuper"]):
        store.conn.execute(f"GRANT {APP_ROLE} TO current_user")
    schema = store.rows("SELECT has_schema_privilege(?, 'public', 'USAGE') AS ok", (APP_ROLE,))
    if not schema or not schema[0]["ok"]:
        store.conn.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    from pheasant.persistence import runtime_role

    if runtime_role.narrowed(store):
        runtime_role.narrow(store)
        return
    create = store.rows("SELECT has_schema_privilege(?, 'public', 'CREATE') AS ok", (APP_ROLE,))
    if not create or not create[0]["ok"]:
        store.conn.execute(f"GRANT CREATE ON SCHEMA public TO {APP_ROLE}")
    for row in store.rows(
        "SELECT c.relname AS name, c.relkind AS kind FROM pg_class c "
        "WHERE c.relnamespace = 'public'::regnamespace AND ("
        "(c.relkind IN ('r', 'p') AND NOT has_table_privilege(?, c.oid, "
        "'SELECT,INSERT,UPDATE,DELETE')) OR "
        "(c.relkind = 'S' AND NOT has_sequence_privilege(?, c.oid, 'USAGE,SELECT,UPDATE')))",
        (APP_ROLE, APP_ROLE),
    ):
        noun = "SEQUENCE" if row["kind"] == "S" else "TABLE"
        store.conn.execute(f'GRANT ALL PRIVILEGES ON {noun} "{row["name"]}" TO {APP_ROLE}')
    defaults = store.rows(
        "SELECT 1 FROM pg_default_acl d JOIN pg_namespace n ON n.oid = d.defaclnamespace "
        "WHERE n.nspname = 'public' AND d.defaclacl::text LIKE ?",
        (f"%{APP_ROLE}=%",),
    )
    if len(defaults) < 2:
        store.conn.execute(
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL PRIVILEGES ON TABLES "
            f"TO {APP_ROLE}"
        )
        store.conn.execute(
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL PRIVILEGES ON SEQUENCES "
            f"TO {APP_ROLE}"
        )


TEXT_MATCH_FUNCTIONS = ("ts_match_vq(tsvector,tsquery)", "ts_match_qv(tsquery,tsvector)")


def _indexable_text_match(store: Any) -> bool:
    waiting = [
        name
        for name in TEXT_MATCH_FUNCTIONS
        if not store.rows(
            "SELECT proleakproof AS ok FROM pg_proc WHERE oid = to_regprocedure(?)", (name,)
        )[0]["ok"]
    ]
    if not waiting:
        return True
    superuser = store.rows("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
    statements = [f"ALTER FUNCTION pg_catalog.{name} LEAKPROOF" for name in waiting]
    if not superuser or not superuser[0]["rolsuper"]:
        logger.warning(
            "Row security keeps the full-text (GIN) indexes from being used, so every graph "
            "search reads its whole table. A superuser fixes it by running once in this "
            "database: %s",
            "; ".join(statements),
        )
        return False
    for statement in statements:
        store.conn.execute(statement)
    store.conn.commit()
    return True


def _row_security(store: Any, enforced: bool) -> None:
    tables = [t for t in policied_tables() if _columns(store, t)] + _partitions(store)
    if enforced:
        _role(store)
        prewarm.install(store)
        _indexable_text_match(store)
        for table in tables:
            _policy(store, table)
            store.conn.commit()
    else:
        for table in tables:
            on = store.rows(
                "SELECT relrowsecurity AS enabled FROM pg_class WHERE oid = to_regclass(?)",
                (table,),
            )
            if on and on[0]["enabled"]:
                store.conn.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
                store.conn.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    store.conn.commit()


def status(store: Any) -> dict[str, Any]:
    tables = [t for t in policied_tables() if _columns(store, t)] + _partitions(store)
    enabled = {
        str(row["name"]): bool(row["forced"])
        for row in store.rows(
            "SELECT relname AS name, relforcerowsecurity AS forced FROM pg_class "
            "WHERE relrowsecurity AND relnamespace = to_regnamespace(current_schema())"
        )
    }
    return {
        "enforced": workspace_scope.REGION.enforced,
        "role": APP_ROLE,
        "tables": len(tables),
        "policied": sorted(t for t in tables if t in enabled),
        "partitioned": _relkind(store, PARTITIONED) == "p",
    }
