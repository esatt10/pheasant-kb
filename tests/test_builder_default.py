from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.api.ui_files import PUBLIC_UI_FILES
from pheasant.persistence import fluid, fluid_canvas, fluid_schema, workspace_rls, workspace_scope
from pheasant.persistence.backends import PostgresBackend
from pheasant.persistence.state_store import StateStore
from pheasant.security.permissions import HTTP_PERMISSIONS, MCP_PERMISSIONS
from pheasant.services.fluid import Fluid
from pheasant.services.fluid_canvas import Canvas
from tests.conftest import seed_source
from tests.test_entra_identity import _config

ADMIN = {"Authorization": "Bearer admin-test-token"}
READER = {"Authorization": "Bearer reader-test-token"}
BUILDER = ("/builder/", "/pilot/", "/scope", "/composition", "/question-companion", "/evidence/")


def _app(tmp_path, monkeypatch, pilot: str | None):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>ui</title>", encoding="utf-8")
    monkeypatch.setenv("PHEASANT_UI_DIST", str(dist))
    monkeypatch.setenv("PHEASANT_API_TOKEN", "admin-test-token")
    monkeypatch.setenv("READER_TEST_TOKEN", "reader-test-token")
    if pilot is None:
        monkeypatch.delenv("PHEASANT_FLUID_PILOT", raising=False)
    else:
        monkeypatch.setenv("PHEASANT_FLUID_PILOT", pilot)
    config = _config(tmp_path)
    config.artifacts.index_on_save = False
    config.security.api_auth.role_tokens = {"READER_TEST_TOKEN": "Reader"}
    return create_app(config, config_path=str(tmp_path / "pheasant.yaml")), config


def _routes(app: Any) -> set[tuple[str, str]]:
    return {
        (method, route.path)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in route.methods or ()
    }


def test_the_builder_answers_without_a_setting(tmp_path, monkeypatch) -> None:
    app, config = _app(tmp_path, monkeypatch, None)
    kb = config.knowledge_base_id
    with TestClient(app) as client:
        opened = client.post("/builder/canvas", headers=ADMIN, json={"kind": "kb", "kb": kb})
        assert opened.status_code == 200, opened.text
        assert client.get("/pilot/boards", headers=ADMIN).json()["boards"] == []
        assert client.get("/extensions", headers=ADMIN).json()["features"] == {"builder": True}
        for path in ("/builder/canvas", "/pilot/boards"):
            assert client.post(path, json={}).status_code == 401
    app.state.engine.close()


def test_zero_switches_the_builder_off_with_a_json_404(tmp_path, monkeypatch) -> None:
    app, _ = _app(tmp_path, monkeypatch, "0")
    assert not [path for _, path in _routes(app) if path.startswith(("/builder/", "/pilot/"))]
    with TestClient(app) as client:
        refused = client.post("/builder/canvas", headers=ADMIN, json={"kind": "kb", "kb": "x"})
        assert refused.status_code == 404
        assert "/builder/canvas" in refused.json()["detail"]
        prefixed = client.post("/api/builder/canvas", headers=ADMIN, json={})
        assert prefixed.status_code == 404
        wrong = client.post("/health", headers=ADMIN, json={})
        assert wrong.status_code == 405
        assert "GET" in wrong.headers["allow"]
        assert client.get("/extensions", headers=ADMIN).json()["features"] == {"builder": False}
        assert client.get("/", headers=ADMIN).status_code == 200
    app.state.engine.close()


def test_every_builder_route_has_a_permission_and_a_reader_changes_no_entity(
    tmp_path, monkeypatch
) -> None:
    on, _ = _app(tmp_path, monkeypatch, None)
    exposed = {
        route
        for route in _routes(on)
        if route[1].startswith(BUILDER) or "question-companions" in route[1]
    }
    assert len(exposed) > 45
    assert {route for route in exposed if route not in HTTP_PERMISSIONS} == set()
    plan = {
        "kind": "merge",
        "entity_id": "a",
        "target_entity_id": "b",
        "reason": "same",
        "expected_revision": 0,
        "idempotency_key": "k",
    }
    with TestClient(on) as client:
        for prefix in ("/pilot/entity-", "/entities/"):
            for tail, body in (
                ("plans", plan),
                ("plans/x/apply", {"preview_token": "t"}),
                ("operations/x/undo", {"expected_revision": 0, "reason": "r"}),
            ):
                refused = client.post(prefix + tail, headers=READER, json=body)
                assert refused.status_code == 403, prefix + tail
                assert refused.json()["permission"] == "sources.manage"
        export = client.post("/builder/question-exports", headers=READER, json={})
        assert export.status_code == 403
    for legacy, name in (
        ("/pilot/entity-plans", "/entities/plans"),
        ("/pilot/entity-plans/{operation_id}/apply", "/entities/plans/{operation_id}/apply"),
        (
            "/pilot/entity-operations/{operation_id}/undo",
            "/entities/operations/{operation_id}/undo",
        ),
    ):
        assert HTTP_PERMISSIONS[("POST", legacy)] == HTTP_PERMISSIONS[("POST", name)]
    assert MCP_PERMISSIONS["plan_pilot_entity_change"] == "sources.manage"
    on.state.engine.close()


def test_icons_and_manifest_are_served_without_a_sign_in_and_nothing_else_is(
    tmp_path, monkeypatch
) -> None:
    public = Path(__file__).resolve().parents[1] / "ui" / "public"
    app, _ = _app(tmp_path, monkeypatch, None)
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
        for icon in manifest.json()["icons"]:
            assert icon["src"] in PUBLIC_UI_FILES
        for private in ("/notes.txt", "/sources", "/manifest.webmanifest/../notes.txt"):
            assert client.get(private).status_code == 401, private
        assert client.post("/manifest.webmanifest").status_code == 401
    app.state.engine.close()
    assert {path.name for path in public.iterdir()} == {
        path.lstrip("/") for path in PUBLIC_UI_FILES - {"/", "/index.html"}
    }


@pytest.fixture()
def enforced(fresh_database: Any):
    workspace_scope.configure("region-kb", enforced=True)
    store = StateStore(
        backend=PostgresBackend(fresh_database(), pool_size=2), lexical_index="pg_textsearch"
    )
    try:
        store.migrate()
        store.conn.execute(f"REVOKE CREATE ON SCHEMA public FROM {workspace_scope.APP_ROLE}")
        store.conn.commit()
        yield store
    finally:
        workspace_scope.configure("", enforced=False)
        store.backend.close()


def test_builder_tables_are_ready_for_a_request_that_may_not_create_them(enforced: Any) -> None:
    with workspace_scope.bind("region-kb", "region-kb"), workspace_scope.as_principal("ada"):
        with pytest.raises(Exception, match="permission denied"):
            enforced.conn.execute("CREATE TABLE IF NOT EXISTS not_allowed(id TEXT)")
        enforced.conn.rollback()
        fluid.initialize(enforced)
        fluid_canvas.initialize(enforced)
        service = Fluid(enforced, lambda actor, kb: True, lambda actor, kb: [])
        board = Canvas(service, "ada")
        assert board.create_board("plan")["revision"] == 0
        assert [entry["id"] for entry in board.list_boards()["boards"]] == ["plan"]
        assert Canvas(service, "grace").list_boards() == {"boards": []}
    assert workspace_rls.status(enforced)


def test_ready_tables_are_not_altered_again(monkeypatch) -> None:
    state = StateStore()
    try:
        assert fluid_schema.prepare(state)
        monkeypatch.setattr(fluid_schema, "_READY", set())

        def refused(*_: Any) -> None:
            raise AssertionError("ran DDL on tables that are complete")

        monkeypatch.setattr(type(state.backend.conn), "executescript", refused)
        assert fluid_schema.prepare(state)
    finally:
        state.close()


def test_a_board_that_lost_an_input_stays_listed_beside_the_others() -> None:
    state = StateStore()
    seed_source(state)
    allowed = {"demo", "gone"}
    service = Fluid(state, lambda actor, kb: kb in allowed, lambda actor, kb: [])
    try:
        canvas = Canvas(service, "ada")
        for board, kb in (("kept", "demo"), ("orphan", "gone")):
            canvas.create_board(board)
            canvas.operate(
                board,
                0,
                "add",
                {"type": "add_card", "id": "c", "knowledge_base": kb, "x": 1, "y": 1},
            )
        allowed.discard("gone")
        listed = {entry["id"]: entry for entry in canvas.list_boards()["boards"]}
        assert len(listed["kept"]["cards"]) == 1
        assert listed["orphan"]["unavailable"] is True
        assert listed["orphan"]["cards"] == []
        with pytest.raises(ValueError, match="board input unavailable"):
            canvas.get_board("orphan")
    finally:
        state.close()


@pytest.mark.parametrize(("pilot", "tools"), [(None, False), ("0", False), ("1", True)])
def test_builder_tools_are_listed_only_when_asked_for(monkeypatch, pilot, tools) -> None:
    pytest.importorskip("mcp")
    from tests.test_mcp_catalog_budget import build, listed

    if pilot is None:
        monkeypatch.delenv("PHEASANT_FLUID_PILOT", raising=False)
    else:
        monkeypatch.setenv("PHEASANT_FLUID_PILOT", pilot)
    names = {tool.name for tool in listed(build(monkeypatch))}
    assert ("knowledge_builder_canvas" in names) is tools
    assert ("list_pilot_boards" in names) is tools


def test_builder_routes_are_observed_as_what_they_do() -> None:
    from pheasant.api.observation_map import rule_for

    for method, path, kind in (
        ("POST", "/compositions/ask", "question"),
        ("POST", "/compositions/search", "search"),
        ("POST", "/builder/questions", "read"),
        ("POST", "/evidence/compare", "read"),
        ("GET", "/pilot/boards", "read"),
        ("POST", "/pilot/boards", "action"),
        ("GET", "/question-companion-jobs/{job_id}", "poll"),
        ("POST", "/scope-plans/{plan_id}/apply", "action"),
    ):
        assert rule_for(method, path).kind == kind, path
    assert rule_for("GET", "/builder/something-new") is None
    assert rule_for("POST", "/pilot/something-new") is None
