from __future__ import annotations

from typing import Any

from pheasant.persistence import workspace_scope

RUNTIME_MARKER = "runtime_role"
MIGRATE_COMMAND = "python -m pheasant.deployment.database migrate"


class SchemaNotReady(RuntimeError): ...


class PartitionMissing(RuntimeError): ...


def managed(store: Any) -> bool:
    return bool(getattr(store, "manage_schema", True))


def runtime_role(store: Any) -> str | None:
    rows = store.rows("SELECT value FROM pheasant_schema_meta WHERE key=?", (RUNTIME_MARKER,))
    return str(rows[0]["value"]) if rows else None


def have(store: Any, table: str) -> bool:
    rows = store.rows("SELECT to_regclass(?) IS NOT NULL AS ok", (f"public.{table}",))
    return bool(rows and rows[0]["ok"])


def _number(value: Any) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return -1


def problems(store: Any) -> list[str]:
    from pheasant.extensions import installed_extensions
    from pheasant.persistence.state_store import SCHEMA_VERSION, required_columns

    with workspace_scope.pool(), workspace_scope.system():
        if not have(store, "pheasant_schema_meta"):
            return ["this database has no pheasant tables"]
        meta = {
            str(row["key"]): str(row["value"])
            for row in store.rows("SELECT key, value FROM pheasant_schema_meta")
        }
        found: list[str] = []
        if _number(meta.get("core")) < _number(SCHEMA_VERSION):
            found.append(f"the schema is version {meta.get('core')}, not {SCHEMA_VERSION}")
        held: dict[str, set[str]] = {}
        for row in store.rows(
            "SELECT c.relname AS name, a.attname AS field FROM pg_class c "
            "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
            "WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p')"
        ):
            held.setdefault(str(row["name"]), set()).add(str(row["field"]))
        for table, column in required_columns().items():
            columns = {column} if isinstance(column, str) else set(column)
            missing = columns - held.get(table, set())
            if missing:
                found.append(f"{table} lacks {', '.join(sorted(missing))}")
        for extension in installed_extensions():
            wanted = len(extension.migrations or ())
            applied = _number(meta.get(f"extension:{extension.id}", 0))
            if applied < wanted:
                found.append(f"{extension.id} is at revision {applied}, not {wanted}")
        found.extend(_index_problems(store))
        found.extend(_security_problems(store, held))
    return found


def invalid_indexes(store: Any) -> list[str]:
    return [
        str(row["name"])
        for row in store.rows(
            "SELECT c.relname AS name FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE NOT i.indisvalid AND c.relnamespace = 'public'::regnamespace ORDER BY c.relname"
        )
    ]


def _index_problems(store: Any) -> list[str]:
    from pheasant.persistence.lexical_index import bm25_index_name

    found = [f"index {name} was left unfinished" for name in invalid_indexes(store)]
    counts = getattr(store, "bm25_counts", None)
    if counts and not have(store, bm25_index_name(counts)):
        found.append("the configured word index (pg_textsearch) is not built")
    return found


def _security_problems(store: Any, held: dict[str, set[str]]) -> list[str]:
    from pheasant.persistence import workspace_rls

    forced = {
        str(row["name"])
        for row in store.rows(
            "SELECT relname AS name FROM pg_class WHERE relrowsecurity AND relforcerowsecurity "
            "AND relnamespace = 'public'::regnamespace"
        )
    }
    if not workspace_scope.REGION.enforced:
        return []
    open_tables = [
        table for table in workspace_rls.policied_tables() if table in held and table not in forced
    ]
    if open_tables:
        return [f"row security is on in the settings and off for {', '.join(open_tables[:5])}"]
    return []


def require(store: Any) -> None:
    found = problems(store)
    if found:
        raise SchemaNotReady(
            "storage.manage_schema is false, so this process does not change the database, and it "
            f"is not ready: {'; '.join(found[:8])}. Run `{MIGRATE_COMMAND}` with the "
            "migration login, then start this process again."
        )
