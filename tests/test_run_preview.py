"""A sync preview never starts work and Run rechecks its source."""

from types import SimpleNamespace

import pytest

from pheasant.persistence.state_store import StateStore
from pheasant.security.authorization import PermissionDenied
from pheasant.security.identity import Identity, bind_identity, reset_identity
from pheasant.services import ServiceContext, run_preview
from pheasant.services.errors import InvalidRequest
from tests.conftest import seed_source


def test_preview_run_checks_permission_scope_and_staleness(loaded_config):
    state = StateStore()
    kb = loaded_config.knowledge_base_id
    seed_source(state, "demo", kb)
    context = ServiceContext(config=loaded_config, state=state, searcher=None)
    request = run_preview.SyncPreviewRequest("demo", kb)
    started = []

    def start(*args):
        started.append(args)
        return {"status": "queued", "job_id": "job"}

    token = bind_identity(Identity("reader@example.com", "entra_token", roles=("Reader",)))
    try:
        with pytest.raises(PermissionDenied):
            run_preview.preview(context, request)
    finally:
        reset_identity(token)
    token = bind_identity(Identity("writer@example.com", "entra_token", roles=("Contributor",)))
    try:
        preview = run_preview.preview(context, request)
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from pheasant.api.run_preview_routes import register_run_preview_routes
        from pheasant.mcp_server.run_preview_tools import register_run_preview_tools

        app = FastAPI()
        register_run_preview_routes(app, services=context, start=start)
        with TestClient(app) as client:
            http = client.post(
                "/activity/sync-preview", json={"source_name": "demo", "knowledge_base": kb}
            )
            assert http.status_code == 200
            assert http.json()["preview_token"] == preview["preview_token"]

        class MCP:
            def __init__(self):
                self.calls = {}

            def tool(self):
                def add(fn):
                    self.calls[fn.__name__] = fn
                    return fn

                return add

        mcp = MCP()
        tools = SimpleNamespace(services=context, start_sync_source=start)
        register_run_preview_tools(mcp, tools, lambda fn: fn)
        assert (
            mcp.calls["preview_sync_run"](kb, "demo")["preview_token"] == preview["preview_token"]
        )
        assert not started
        assert preview["duration"] == "unknown" and preview["calls"] == "unknown"
        state.execute("UPDATE sources SET config_json=? WHERE id=?", ('{"changed":true}', "demo"))
        with pytest.raises(InvalidRequest, match="preview changed"):
            run_preview.run(context, request, preview["preview_token"], start)
        assert not started
        preview = run_preview.preview(context, request)
        result = run_preview.run(context, request, preview["preview_token"], start)
        assert result["job_id"] == "job" and started == [(kb, "demo", "incremental")]
        with pytest.raises(InvalidRequest):
            run_preview.preview(context, run_preview.SyncPreviewRequest("demo", kb, "unknown"))
    finally:
        reset_identity(token)
        state.close()
