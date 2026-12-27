from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import schema_check, workspace_scope
from pheasant.persistence.workspace_scope import APP_ROLE

DML = "SELECT, INSERT, UPDATE, DELETE"
EXTRA = "TRUNCATE, REFERENCES, TRIGGER, MAINTAIN"
NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")


def narrowed(store: Any) -> bool:
    return schema_check.runtime_role(store) is not None


def narrow(store: Any) -> None:
    conn = store.conn
    conn.execute(f"REVOKE CREATE ON SCHEMA public FROM {APP_ROLE}")
    conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    conn.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    conn.execute(f"REVOKE {EXTRA} ON ALL TABLES IN SCHEMA public FROM {APP_ROLE}")
    conn.execute(f"GRANT {DML} ON ALL TABLES IN SCHEMA public TO {APP_ROLE}")
    conn.execute(f"GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE}")
    conn.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE {EXTRA} ON TABLES FROM {APP_ROLE}"
    )
    conn.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT {DML} ON TABLES TO {APP_ROLE}")
    conn.execute(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT, UPDATE ON SEQUENCES "
        f"TO {APP_ROLE}"
    )
    conn.commit()


def grant(store: Any, role: str, password: str | None = None) -> dict[str, Any]:
    if not NAME.fullmatch(role) or role == APP_ROLE:
        raise ValueError(f"not a usable login name: {role!r}")
    with workspace_scope.pool(), workspace_scope.system():
        me = str(store.rows("SELECT current_user AS name")[0]["name"])
        if role == me:
            raise ValueError("the runtime login must not be the migration login")
        held = store.rows(
            "SELECT rolsuper, rolbypassrls, rolcreatedb, rolcreaterole FROM pg_roles "
            "WHERE rolname=?",
            (role,),
        )
        created = not held
        if held and any(held[0][name] for name in ("rolsuper", "rolbypassrls", "rolcreaterole")):
            raise ValueError(
                f"{role} is a superuser, can create roles or skips row security; use another login"
            )
        if created and not password:
            raise ValueError(f"{role} does not exist, and no password was given to create it")
        if created:
            quoted = store.rows("SELECT quote_literal(?) AS text", (password,))[0]["text"]
            store.conn.execute(
                f"CREATE ROLE {role} LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE "
                f"PASSWORD {quoted}"
            )
        if not store.rows("SELECT 1 FROM pg_roles WHERE rolname=?", (APP_ROLE,)):
            store.conn.execute(f"CREATE ROLE {APP_ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS")
        owned = store.rows(
            "SELECT c.relname AS name FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner "
            "WHERE r.rolname = ? AND c.relnamespace = 'public'::regnamespace LIMIT 1",
            (role,),
        )
        if owned:
            raise ValueError(f"{role} owns {owned[0]['name']}; a runtime login may own nothing")
        store.conn.execute(f"GRANT {APP_ROLE} TO {role}")
        store.conn.execute(
            "INSERT INTO pheasant_schema_meta(key, value, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (schema_check.RUNTIME_MARKER, role, datetime.now(UTC).isoformat()),
        )
        store.conn.commit()
        narrow(store)
        from pheasant.persistence import document_history

        document_history._grant(store)
    return {"role": role, "created": created}


def describe(store: Any) -> dict[str, Any]:
    with workspace_scope.pool(), workspace_scope.system():
        row = store.rows(
            "SELECT current_user AS name, r.rolsuper AS superuser, r.rolbypassrls AS bypasses, "
            "r.rolcreaterole AS creates_roles, "
            "has_schema_privilege(current_user, 'public', 'CREATE') AS creates_tables, "
            "(SELECT count(*) FROM pg_class c WHERE c.relowner = r.oid "
            "AND c.relnamespace = 'public'::regnamespace) AS owns "
            "FROM pg_roles r WHERE r.rolname = current_user"
        )[0]
    held = {key: row[key] for key in ("name", "superuser", "bypasses", "creates_roles")}
    held |= {"creates_tables": row["creates_tables"], "owns": int(row["owns"])}
    held["least_privilege"] = not (
        held["superuser"]
        or held["bypasses"]
        or held["creates_roles"]
        or held["creates_tables"]
        or held["owns"]
    )
    return held
