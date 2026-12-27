from __future__ import annotations

import contextlib
import json
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest
import yaml
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.loader import load_config
from pheasant.deployment import database, schema_commands
from pheasant.persistence import pg_driver, runtime_role, schema_check, workspace_rls
from pheasant.persistence import workspace_scope as scope
from pheasant.persistence.state_store import StateStore

ADMIN = {"Authorization": "Bearer admin-token"}


def _as(dsn: str, user: str, password: str) -> str:
    parts = urlsplit(dsn)
    host = parts.netloc.rsplit("@", 1)[-1]
    return urlunsplit(parts._replace(netloc=f"{user}:{password}@{host}"))


def _run(dsn: str, *statements: str) -> None:
    with pg_driver.connect(dsn, autocommit=True, scoped=False) as conn:
        for statement in statements:
            conn.execute(statement)


def _config_file(tmp_path: Path, **storage: Any) -> Path:
    for name in ("ws/notes", "state", "exports"):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    (tmp_path / "ws/notes/owls.md").write_text(
        "# Owls\n\nAn owl roosts in the barn and hunts mice at night.\n", encoding="utf-8"
    )
    path = tmp_path / "pheasant.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "pheasant": {
                    "name": "kb",
                    "defaults": "standalone",
                    "workspace_root": str(tmp_path / "ws"),
                    "state_path": str(tmp_path / "state"),
                    "exports_path": str(tmp_path / "exports"),
                },
                "storage": {
                    "lexical_index": "pg_textsearch",
                    "row_security": True,
                    "manage_schema": False,
                    **storage,
                },
                "search": {
                    "embeddings": {"enabled": True, "provider": "stub", "dimensions": 32},
                    "vector_store": {"provider": "numpy"},
                },
                "artifacts": {"index_on_save": False},
                "sources": [
                    {
                        "name": "notes",
                        "type": "document_folder",
                        "path": "notes",
                        "include": ["**/*.md"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


@pytest.fixture
def logins(fresh_database, monkeypatch) -> Iterator[SimpleNamespace]:
    admin = fresh_database()
    tag = uuid.uuid4().hex[:8]
    name = urlsplit(admin).path.lstrip("/")
    migrator, runtime = f"mig_{tag}", f"run_{tag}"
    _run(
        admin,
        f"CREATE ROLE {migrator} LOGIN NOSUPERUSER CREATEROLE PASSWORD 'm'",
        "DROP SCHEMA public CASCADE",
        "DROP SCHEMA IF EXISTS pheasant_asof CASCADE",
        f"ALTER DATABASE {name} OWNER TO {migrator}",
        f"CREATE SCHEMA public AUTHORIZATION {migrator}",
        "CREATE EXTENSION IF NOT EXISTS pg_textsearch SCHEMA public",
    )
    held = _run_app_role(admin, migrator)
    monkeypatch.setenv(schema_commands.PASSWORD_ENV, "r")
    monkeypatch.setenv(schema_commands.MIGRATION_DSN_ENV, _as(admin, migrator, "m"))
    monkeypatch.setenv("PHEASANT_API_TOKEN", "admin-token")
    yield SimpleNamespace(
        admin=admin,
        migrator=migrator,
        runtime=runtime,
        migration_dsn=_as(admin, migrator, "m"),
        runtime_dsn=_as(admin, runtime, "r"),
        held=held,
    )
    scope.configure("kb", enforced=False)
    _run(admin, f"REASSIGN OWNED BY {migrator} TO CURRENT_USER", f"DROP OWNED BY {migrator}")
    with pg_driver.connect(admin, autocommit=True, scoped=False) as conn:
        if conn.execute("SELECT 1 FROM pg_roles WHERE rolname=$1", (runtime,)).rows:
            conn.execute(f"DROP OWNED BY {runtime}")
            conn.execute(f"DROP ROLE {runtime}")
        conn.execute(f"DROP ROLE {migrator}")


def _run_app_role(admin: str, migrator: str) -> None:
    with pg_driver.connect(admin, autocommit=True, scoped=False) as conn:
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='pheasant_app'").rows:
            with contextlib.suppress(pg_driver.IntegrityError):
                conn.execute("CREATE ROLE pheasant_app NOLOGIN NOSUPERUSER NOBYPASSRLS")
        conn.execute(f"GRANT pheasant_app TO {migrator} WITH ADMIN OPTION")


def _prepare(logins: Any, config: Path, capsys: Any = None) -> dict[str, Any]:
    assert database.main(["migrate", "--config", str(config)]) == 0
    said = capsys.readouterr().out if capsys else "{\n}"
    report, _end = json.JSONDecoder().raw_decode(said[said.index("{\n") :])
    assert database.main(["grant-runtime", logins.runtime, "--config", str(config)]) == 0
    return report


def test_a_region_runs_on_a_login_that_can_change_nothing(logins, tmp_path, monkeypatch, capsys):
    config = _config_file(tmp_path)
    report = _prepare(logins, config, capsys)
    assert report["ready"] and report["problems"] == []
    capsys.readouterr()
    monkeypatch.setenv("PHEASANT_DATABASE_URL", logins.runtime_dsn)

    app = create_app(load_config(config), config_path=str(config))
    with TestClient(app) as client:
        assert client.post("/sync/notes", headers=ADMIN).status_code == 200
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            found = client.post(
                "/search", json={"query": "owl barn", "mode": "hybrid"}, headers=ADMIN
            )
            if found.json().get("results"):
                break
            time.sleep(0.2)
        assert found.json()["results"], found.text
        for path in ("/sources", "/documents", "/graph/diagnostics", "/models", "/health"):
            assert client.get(path, headers=ADMIN).status_code == 200, path
        state = app.state.state
        held = runtime_role.describe(state)
        assert held["least_privilege"] and held["owns"] == 0 and held["name"] == logins.runtime
        with scope.pool(), scope.system():
            assert workspace_rls.status(state)["policied"]
    app.state.engine.close()

    for statement in (
        "CREATE TABLE public.mine (id int)",
        "DROP TABLE public.chunks",
        "ALTER TABLE public.artifacts DISABLE ROW LEVEL SECURITY",
        "DROP TRIGGER usage_daily_append_only ON public.usage_daily",
        "TRUNCATE public.sources",
        "ALTER ROLE CURRENT_USER BYPASSRLS",
        "SET ROLE " + logins.migrator,
    ):
        with pytest.raises(pg_driver.Error):
            _run(logins.runtime_dsn, statement)


def test_a_region_whose_tables_are_behind_does_not_start(logins, tmp_path, monkeypatch, capsys):
    path = _config_file(tmp_path)
    _prepare(logins, path)
    config = load_config(path)
    monkeypatch.setenv("PHEASANT_DATABASE_URL", logins.runtime_dsn)
    store = StateStore.from_config(config)
    store.migrate()
    _run(logins.admin, "ALTER TABLE public.chunks DROP COLUMN page_end CASCADE")
    with pytest.raises(schema_check.SchemaNotReady, match="chunks lacks page_end"):
        store.migrate()
    assert database.main(["migrate", "--config", str(path)]) == 0
    store.migrate()
    _run(logins.admin, "ALTER TABLE public.artifacts DISABLE ROW LEVEL SECURITY")
    with pytest.raises(schema_check.SchemaNotReady, match="off for artifacts"):
        store.migrate()
    assert database.main(["migrate", "--config", str(path)]) == 0
    store.migrate()
    store.close()


def test_a_company_needs_its_place_made_first(logins, tmp_path, monkeypatch, capsys):
    from pheasant.services import workspaces
    from pheasant.services.errors import WorkspaceConflict

    path = _config_file(tmp_path)
    _prepare(logins, path)
    config = load_config(path)
    monkeypatch.setenv("PHEASANT_DATABASE_URL", logins.runtime_dsn)
    store = StateStore.from_config(config)
    store.migrate()
    context = SimpleNamespace(state=store, config=config)
    monkeypatch.setattr(workspaces, "_require_operator", lambda _context: None)
    monkeypatch.setattr(workspaces, "_audit", lambda *a, **k: None)
    with pytest.raises(WorkspaceConflict, match="add-company acme"):
        workspaces.create(context, "acme", unit="here")
    assert not store.rows("SELECT 1 FROM workspaces WHERE workspace_id='acme'")
    assert database.main(["add-company", "acme", "--config", str(path)]) == 0
    assert workspaces.create(context, "acme", unit="here")["workspace_id"] == "acme"
    table = scope.partition_table("acme")
    with scope.pool(), scope.system():
        assert table in workspace_rls.status(store)["policied"]
    assert runtime_role.describe(store)["least_privilege"]
    store.close()


def test_a_migration_does_not_queue_everyone_behind_a_busy_table(logins, tmp_path, capsys):
    path = _config_file(tmp_path)
    _prepare(logins, path)
    _run(logins.admin, "ALTER TABLE public.artifacts DISABLE ROW LEVEL SECURITY")
    reader = pg_driver.connect(logins.admin, scoped=False)
    reader.execute("SELECT count(*) FROM public.artifacts")
    config = schema_commands._config(str(path))
    outcome: list[Any] = []

    def migrate() -> None:
        outcome.append(schema_commands.migrate_politely(config, logins.migration_dsn, 0.5))

    worker = threading.Thread(target=migrate)
    started = time.monotonic()
    worker.start()
    time.sleep(1.0)
    waited: list[float] = []
    for _ in range(5):
        at = time.monotonic()
        _run(logins.admin, "SELECT count(*) FROM public.artifacts")
        waited.append(time.monotonic() - at)
    reader.rollback()
    reader.close()
    worker.join(60)
    assert outcome and outcome[0]["ready"] and outcome[0]["attempts"] > 1
    assert max(waited) < 2.0, waited
    assert time.monotonic() - started < 60


def test_an_index_left_unfinished_is_reported_and_rebuilt(logins, tmp_path, capsys):
    from pheasant.persistence.derived_indexes import EDGE_TYPE_INDEX

    path = _config_file(tmp_path)
    _prepare(logins, path)
    _run(
        logins.admin,
        f"UPDATE pg_index SET indisvalid=false WHERE indexrelid='{EDGE_TYPE_INDEX}'::regclass",
    )
    store = schema_commands.open_store(schema_commands._config(str(path)), logins.migration_dsn)
    assert f"index {EDGE_TYPE_INDEX} was left unfinished" in schema_check.problems(store)
    assert schema_commands.migrate(store)["ready"]
    store.close()


def test_a_runtime_login_that_could_change_things_is_refused(logins, tmp_path, capsys):
    path = _config_file(tmp_path)
    assert database.main(["migrate", "--config", str(path)]) == 0
    capsys.readouterr()
    assert database.main(["grant-runtime", logins.migrator, "--config", str(path)]) == 1
    assert "must not be the migration login" in capsys.readouterr().err
    _run(logins.admin, f"CREATE ROLE {logins.runtime} LOGIN BYPASSRLS PASSWORD 'r'")
    assert database.main(["grant-runtime", logins.runtime, "--config", str(path)]) == 1
    assert "skips row security" in capsys.readouterr().err
