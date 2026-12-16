"""Small attachments and uploads retain the KB selected at submission."""

import base64
import time

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import attachments


def test_uploads_and_patch_attachments_stay_in_selected_kb(tmp_path, monkeypatch):
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "local-workspace",
                "defaults": "standalone",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(tmp_path),
                "exports_path": str(tmp_path / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "artifacts": {"index_on_save": False},
            "assistant": {"provider": "none"},
            "sources": [],
        }
    )
    app = create_app(config, config_path=tmp_path / "pheasant.yaml")
    started = []
    monkeypatch.setattr(
        attachments, "archive_start", lambda _context, name: started.append(name) or {}
    )
    patch = b"--- a/file.txt\n+++ b/file.txt\n@@ -1 +1 @@\n-old\n+new scopecheck\n"
    with TestClient(app) as client:
        for kb in ("pool-one", "pool-two"):
            response = client.post("/knowledge-bases", json={"name": kb})
            assert response.status_code == 200, response.text
        small = client.post(
            "/assistant/attachments",
            headers={"x-pheasant-knowledge-base": "pool-one"},
            json={
                "knowledge_base": "pool-one",
                "content_encoding": "base64",
                "documents": [
                    {"relative_path": "fix.patch", "text": base64.b64encode(patch).decode()}
                ],
            },
        )
        assert small.status_code == 200, small.text
        assert small.json()["knowledge_base"] == "pool-one"
        assert small.json()["source_name"] == "pool-one~uploads"
        assert started == ["pool-one~uploads"]
        uploaded = client.post(
            "/sources/upload",
            headers={"x-pheasant-knowledge-base": "pool-two"},
            data={
                "knowledge_base": "pool-two",
                "source_name": "uploads",
                "sync_now": "false",
                "background": "true",
            },
            files={"files": ("other.patch", patch, "text/plain")},
        )
        assert uploaded.status_code == 200, uploaded.text
        assert uploaded.json()["knowledge_base"] == "pool-two"
        assert uploaded.json()["source_name"] == "pool-two~uploads"
        job_id = uploaded.json()["job_id"]
        for _ in range(100):
            job = client.get(f"/jobs/{job_id}").json()
            if not job["active"]:
                break
            time.sleep(0.05)
        assert job["status"] == "succeeded", job
        assert job["result"]["knowledge_base"] == "pool-two"
        assert job["result"]["source_name"] == "pool-two~uploads"
        default = client.post(
            "/sources/upload",
            data={"source_name": "uploads", "sync_now": "false"},
            files={"files": ("default.patch", patch, "text/plain")},
        )
        assert default.status_code == 200 and default.json()["source_name"] == "uploads"
        bad = client.post(
            "/sources/upload",
            headers={"x-pheasant-knowledge-base": "pool-one"},
            data={"knowledge_base": "pool-two", "source_name": "uploads", "sync_now": "false"},
            files={"files": ("wrong.patch", patch, "text/plain")},
        )
        assert bad.status_code == 422
        assert not (tmp_path / "state" / "uploads" / "pool-one~uploads" / "wrong.patch").exists()
        for kb, name in (
            ("pool-one", "pool-one~uploads"),
            ("pool-two", "pool-two~uploads"),
            (config.knowledge_base_id, "uploads"),
        ):
            row = app.state.state.get_source(name)
            assert row["knowledge_base_id"] == kb
        foreign = client.post(
            "/sources/upload",
            headers={"x-pheasant-knowledge-base": "pool-one"},
            data={
                "knowledge_base": "pool-one",
                "source_name": "pool-two~uploads",
                "sync_now": "false",
            },
            files={"files": ("foreign.patch", patch, "text/plain")},
        )
        assert foreign.status_code == 422
        app.state.engine.sync_source("pool-one~uploads", "incremental")
        documents = client.get(
            "/documents", headers={"x-pheasant-knowledge-base": "pool-one"}
        ).json()
        assert any(d["path"] == "fix.patch" for d in documents["documents"])
        visibility_token = small.json()["visibility"]["token"]
        visible = client.get(
            "/visibility/wait",
            headers={"x-pheasant-knowledge-base": "pool-one"},
            params={"token": visibility_token, "timeout_seconds": 0},
        )
        assert visible.status_code == 200 and visible.json()["knowledge_base"] == "pool-one"
        assert (
            client.get(
                "/visibility/wait", params={"token": visibility_token, "timeout_seconds": 0}
            ).status_code
            == 404
        )
        from pheasant.security.authorization import PermissionDenied
        from pheasant.security.identity import Identity, bind_identity, reset_identity
        from pheasant.services import ServiceContext, ingestion, quick_add
        from pheasant.services.archive import Indexing

        reader = bind_identity(Identity("reader@example.com", "entra_token", roles=("Reader",)))
        try:
            with pytest.raises(PermissionDenied):
                ingestion.resolve_write_kb(
                    ServiceContext(config=config, state=app.state.state, searcher=None), "pool-one"
                )
        finally:
            reset_identity(reader)
        remote_context = ServiceContext(
            config=config,
            state=app.state.state,
            searcher=None,
            indexing=Indexing(local=False, start_sync=lambda _name: {}),
        )
        first = quick_add.add_targets(
            remote_context,
            quick_add.AddTargetRequest(
                target="https://github.com/example/project", knowledge_base="pool-one"
            ),
        )
        second = quick_add.add_targets(
            remote_context,
            quick_add.AddTargetRequest(
                target="https://github.com/example/project", knowledge_base="pool-two"
            ),
        )
        assert first["sources"][0]["name"] == "pool-one~project"
        assert second["sources"][0]["name"] == "pool-two~project"
        assert (
            first["sources"][0]["repo"]["clone_path"] != second["sources"][0]["repo"]["clone_path"]
        )
        tools = PheasantTools(config)
        try:
            submission = tools.submit_documents(
                "pool-two", [{"relative_path": "mcp.patch", "text": patch.decode()}]
            )
            assert submission["knowledge_base"] == "pool-two"
            assert submission["source_name"] == "pool-two~submissions"
            seen = []
            monkeypatch.setattr(
                tools,
                "start_sync_source",
                lambda kb, source, mode: seen.append((kb, source, mode)) or {"id": "job"},
            )
            tools._sync_for_archive("pool-two~submissions")
            assert seen == [("pool-two", "pool-two~submissions", "incremental")]
            from pheasant.mcp_server import sync_dispatch
            from pheasant.sync import queue

            class CaptureQueue:
                def __init__(self):
                    self.task = None

                def publish(self, task):
                    self.task = task

                def close(self):
                    pass

            captured = CaptureQueue()
            monkeypatch.setattr(queue, "queue_from_config", lambda _config, _state: captured)
            sync_dispatch.publish(config, app.state.state, "pool-two~submissions", "incremental")
            assert captured.task.payload["origin_knowledge_base"] == "pool-two"

        finally:
            tools.engine.close()
