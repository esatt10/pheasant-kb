from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

MIGRATION_DSN_ENV = "PHEASANT_MIGRATION_DATABASE_URL"
PASSWORD_ENV = "PHEASANT_RUNTIME_DATABASE_PASSWORD"
LOCK_NOT_AVAILABLE = "55P03"
RETRIES = 5


def with_lock_limit(dsn: str, seconds: float) -> str:
    setting = f"-c lock_timeout={max(1, int(seconds * 1000))}"
    if "://" in dsn:
        return f"{dsn}{'&' if '?' in dsn else '?'}options={quote(setting)}"
    return f"{dsn} options='{setting}'"


def _config(path: str) -> Any:
    from pheasant.config.loader import load_config

    config = load_config(Path(path))
    config.storage.manage_schema = True
    config.storage.pool_size = 2
    return config


def open_store(config: Any, dsn: str) -> Any:
    from pheasant.persistence.state_store import StateStore

    held = os.environ.get(MIGRATION_DSN_ENV + "_ACTIVE")
    os.environ[MIGRATION_DSN_ENV + "_ACTIVE"] = dsn
    kept, config.storage.dsn_env = config.storage.dsn_env, MIGRATION_DSN_ENV + "_ACTIVE"
    try:
        return StateStore.from_config(config)
    finally:
        config.storage.dsn_env = kept
        if held is None:
            os.environ.pop(MIGRATION_DSN_ENV + "_ACTIVE", None)
        else:
            os.environ[MIGRATION_DSN_ENV + "_ACTIVE"] = held


def migrate(store: Any) -> dict[str, Any]:
    from pheasant.persistence import fluid_schema, lazy_tables, schema_check, workspace_scope
    from pheasant.search.node_index import NodeIndex
    from pheasant.sync import index_builder

    started = time.monotonic()
    store.migrate()
    with workspace_scope.pool(), workspace_scope.system():
        if not fluid_schema.prepare(store):
            raise RuntimeError("the Knowledge Builder tables could not be prepared")
        for table in lazy_tables.TABLES:
            lazy_tables.ensure(store, table)
        NodeIndex(store).ensure()
        builds = {
            name: index_builder.build(store, name) for name in index_builder.BACKGROUND_INDEXES
        }
        if schema_check.runtime_role(store):
            from pheasant.persistence import runtime_role

            runtime_role.narrow(store)
        left = schema_check.problems(store)
    waiting = sorted(name for name, outcome in builds.items() if outcome != index_builder.DONE)
    return {
        "ready": not left,
        "problems": left,
        "indexes_waiting": waiting,
        "seconds": round(time.monotonic() - started, 1),
    }


def migrate_politely(config: Any, dsn: str, lock_seconds: float, retries: int = RETRIES) -> dict:
    from pheasant.persistence.pg_driver import Error

    for attempt in range(1, retries + 1):
        store = open_store(config, with_lock_limit(dsn, lock_seconds))
        try:
            return {**migrate(store), "attempts": attempt}
        except Error as exc:
            if exc.sqlstate != LOCK_NOT_AVAILABLE or attempt == retries:
                raise
            print(
                f"pheasant: a table is in use; nothing waited behind this. Trying again "
                f"({attempt}/{retries})",
                file=sys.stderr,
            )
        finally:
            store.close()
        time.sleep(min(10.0, float(attempt)))
    raise RuntimeError("no attempt was made")


def add_company(store: Any, workspace_id: str) -> dict[str, Any]:
    from pheasant.persistence import schema_check, workspace_rls, workspace_scope

    if not workspace_scope.valid(workspace_id):
        raise ValueError(f"not a company id: {workspace_id!r}")
    schema_check.require(store)
    with workspace_scope.system(), store.backend.schema_lock():
        made = workspace_rls.ensure_partitions(store, [workspace_id])
    if schema_check.runtime_role(store):
        from pheasant.persistence import runtime_role

        with workspace_scope.pool(), workspace_scope.system():
            runtime_role.narrow(store)
    return {"company": workspace_id, "created": made}


def run(args: Any, dsn: str) -> int:
    config = _config(args.config)
    if args.command == "migrate":
        report = migrate_politely(config, dsn, args.lock_timeout)
        from pheasant.persistence import fleet_store

        if fleet_store.open_store(config) is not None:
            report["fleet_directory"] = "ready"
            fleet_store.close_all()
        print(json.dumps(report, indent=2))
        return 0 if report["ready"] else 1
    store = open_store(config, with_lock_limit(dsn, args.lock_timeout))
    try:
        if args.command == "grant-runtime":
            from pheasant.persistence import runtime_role

            report = runtime_role.grant(store, args.role, os.environ.get(PASSWORD_ENV))
        else:
            report = add_company(store, args.company)
    finally:
        store.close()
    print(json.dumps(report, indent=2))
    return 0
