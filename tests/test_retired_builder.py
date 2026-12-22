from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.api.ui_files import PUBLIC_UI_FILES
from pheasant.persistence import retired_tables
from pheasant.persistence.state_store import StateStore
from tests.conftest import seed_source
from tests.test_entra_identity import _config

ADMIN = {"Authorization": "Bearer admin-test-token"}


@pytest.fixture()
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>ui</title>", encoding="utf-8")
    monkeypatch.setenv("PHEASANT_UI_DIST", str(dist))
    monkeypatch.setenv("PHEASANT_API_TOKEN", "admin-test-token")
    config = _config(tmp_path)
    config.artifacts.index_on_save = False
    built = create_app(config, config_path=str(tmp_path / "pheasant.yaml"))
    yield built
    built.state.engine.close()


def test_the_builder_routes_are_gone_even_with_its_old_switch(app: Any) -> None:
    with TestClient(app) as client:
        for method, path in (
            ("POST", "/builder/canvas"),
            ("GET", "/scopes"),
            ("GET", "/pilot/boards"),
            ("POST", "/compositions/ask"),
            ("GET", "/question-companion-jobs"),
            ("GET", "/composition-history"),
            ("GET", "/assistant/suggestions"),
        ):
            answered = client.request(method, path, headers=ADMIN, json={})
            assert answered.status_code == 404, (path, answered.status_code)
        assert "features" not in client.get("/extensions", headers=ADMIN).json()


def test_icons_and_manifest_are_served_without_a_sign_in_and_nothing_else_is(
    app: Any, tmp_path: Path
) -> None:
    public = Path(__file__).resolve().parents[1] / "ui" / "public"
    for name in ("apple-touch-icon.png", "manifest.webmanifest"):
        (tmp_path / "dist" / name).write_bytes((public / name).read_bytes())
    (tmp_path / "dist" / "notes.txt").write_text("not public", encoding="utf-8")
    with TestClient(app) as client:
        icon = client.get("/apple-touch-icon.png")
        assert (icon.status_code, icon.headers["content-type"]) == (200, "image/png")
        manifest = client.get("/manifest.webmanifest")
        assert manifest.status_code == 200
        assert manifest.headers["content-type"].startswith("application/manifest+json")
        assert manifest.json()["display"] == "standalone"
        for entry in manifest.json()["icons"]:
            assert entry["src"] in PUBLIC_UI_FILES
        for private in ("/notes.txt", "/sources", "/manifest.webmanifest/../notes.txt"):
            assert client.get(private).status_code == 401, private
        assert client.post("/manifest.webmanifest").status_code == 401
    assert {path.name for path in public.iterdir()} == {
        path.lstrip("/") for path in PUBLIC_UI_FILES - {"/", "/index.html"}
    }


def _artifact(state: StateStore, name: str) -> None:
    state.execute(
        "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256) VALUES(?,?,?,?,?,?)",
        (name, "demo", "document", name, name, name),
    )


def test_a_new_region_has_no_builder_tables_and_deletes_documents_without_them() -> None:
    state = StateStore()
    seed_source(state)
    try:
        assert retired_tables.present(state) == frozenset()
        _artifact(state, "a")
        assert state.delete_artifacts(["a"]) == 1
        state.delete_source("demo")
        retired_tables.forget_expired(state)
    finally:
        state.close()


def test_an_upgraded_region_keeps_its_rows_but_not_quotes_of_deleted_documents() -> None:
    state = StateStore()
    seed_source(state)
    try:
        for table in retired_tables.QUOTED_TABLES:
            state.execute(f"CREATE TABLE {table} (artifact_id TEXT, note TEXT)")
        state.execute("CREATE TABLE fluid_evidence_versions (run_id TEXT, expires_at TEXT)")
        state.execute("CREATE TABLE fluid_heads (owner TEXT, id TEXT)")
        state.execute("INSERT INTO fluid_heads VALUES('ada', 'saved')")
        for name in ("a", "b", "c"):
            _artifact(state, name)
            for table in retired_tables.QUOTED_TABLES:
                state.execute(f"INSERT INTO {table} VALUES(?, 'quoted text')", (name,))
        for run, expires in (("old", "2020-01-01"), ("new", "2999-01-01"), ("none", None)):
            state.execute("INSERT INTO fluid_evidence_versions VALUES(?, ?)", (run, expires))

        def held(table: str) -> set[str]:
            return {str(row["artifact_id"]) for row in state.rows(f"SELECT * FROM {table}")}

        state.delete_artifacts(["a"])
        assert all(held(table) == {"b", "c"} for table in retired_tables.QUOTED_TABLES)
        retired_tables.forget_expired(state)
        runs = state.rows("SELECT run_id FROM fluid_evidence_versions")
        assert [row["run_id"] for row in runs] == ["new"]
        state.migrate()
        assert state.rows("SELECT id FROM fluid_heads")[0]["id"] == "saved"
        state.delete_source("demo")
        assert all(held(table) == set() for table in retired_tables.QUOTED_TABLES)
    finally:
        state.close()
