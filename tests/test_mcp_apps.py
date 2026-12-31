from __future__ import annotations

import base64
import json
import re
from pathlib import Path

import pytest

from pheasant.mcp_server.assistant_tools import APP_MIME, APP_URI, app_html

FIXTURE_IMAGE = Path(__file__).parent / "fixtures" / "sample_workspace" / "images" / "diagram.png"


def test_the_view_is_self_contained_and_builds_no_markup_from_data() -> None:
    html = app_html()

    assert html.lstrip().lower().startswith("<!doctype html>")
    assert not re.search(r"<(script|link|img)[^>]+(src|href)\s*=\s*[\"']?(https?:)?//", html)
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert sink not in html, f"the view must not use {sink}"
    assert '"2026-01-26"' in html and "ui/initialize" in html
    assert "ui/notifications/tool-result" in html


def test_the_artifact_view_is_self_contained_and_frames_what_it_shows() -> None:
    from pheasant.mcp_server.artifact_tools import artifact_app_html

    html = artifact_app_html()
    assert html.lstrip().lower().startswith("<!doctype html>")
    assert not re.search(r"<(script|link|img)[^>]+(src|href)\s*=\s*[\"']?(https?:)?//", html)
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert sink not in html, f"the view must not use {sink}"
    assert 'sandbox: "allow-scripts"' in html and "frame.srcdoc" in html
    assert '"2026-01-26"' in html and "view_artifact" in html


@pytest.mark.asyncio
async def test_a_real_client_sees_the_app_the_tools_and_the_image(tmp_path: Path) -> None:
    pytest.importorskip("mcp")
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    from pheasant.api.app import create_app
    from pheasant.config.loader import load_config

    workspace = tmp_path / "workspace"
    (workspace / "images").mkdir(parents=True)
    (workspace / "images" / "diagram.png").write_bytes(FIXTURE_IMAGE.read_bytes())
    (workspace / "guide.md").write_text(
        "# Guide\n\n![Topology](images/diagram.png)\n", encoding="utf-8"
    )
    config_path = tmp_path / "pheasant.yaml"
    config_path.write_text(
        f"""pheasant:
  name: mcp-apps
  state_path: {tmp_path / "state"}
  exports_path: {tmp_path / "exports"}
  workspace_root: {workspace}
sync:
  watcher:
    enabled: false
  scheduler:
    enabled: false
# save_artifact below must not start a real sync child: it outlived the
# test and held CI open for half an hour.
artifacts:
  index_on_save: false
sources:
  - name: docs
    type: document_folder
    path: {workspace}
    include: ["**/*.md", "**/*.png"]
""",
        encoding="utf-8",
    )
    from pheasant.sync.engine import SyncEngine

    indexer = SyncEngine(load_config(config_path))
    indexer.sync_source("docs", "full")
    indexer.close()
    app = create_app(load_config(config_path), config_path=str(config_path))
    base = "http://localhost:8765"
    try:
        async with app.router.lifespan_context(app):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url=base
            ) as http_client:
                transport = streamable_http_client(f"{base}/mcp/all", http_client=http_client)
                async with Client(transport) as client:
                    tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                    assert "memory_write" not in tools
                    for name in (
                        "record_artifact",
                        "list_artifact_records",
                        "list_artifact_candidates",
                        "consolidate_artifacts",
                        "synthesize_artifacts",
                        "save_retrieval_baseline",
                        "delete_evaluation_run",
                        "delete_tuning_experiment",
                    ):
                        assert name in tools
                    for name in ("ask_knowledge_base", "create_visual", "get_image"):
                        meta = tools[name].meta or {}
                        assert meta.get("ui", {}).get("resourceUri") == APP_URI, name
                        assert meta.get("ui/resourceUri") == APP_URI, name

                    resources = {str(r.uri): r for r in (await client.list_resources()).resources}
                    assert resources[APP_URI].mime_type == APP_MIME
                    read = await client.read_resource(APP_URI)
                    assert read.contents[0].mime_type == APP_MIME
                    assert read.contents[0].text == app_html()

                    from pheasant.mcp_server.artifact_tools import ARTIFACT_APP_URI

                    assert resources[ARTIFACT_APP_URI].mime_type == APP_MIME
                    meta = tools["get_artifact"].meta or {}
                    assert meta.get("ui", {}).get("resourceUri") == ARTIFACT_APP_URI
                    saved = await client.call_tool(
                        "save_artifact",
                        {"knowledge_base": "mcp-apps", "title": "Notes", "markdown": "# Notes"},
                    )
                    assert not saved.is_error, saved
                    artifact_id = json.loads(saved.content[0].text)["id"]
                    viewed = await client.call_tool(
                        "view_artifact", {"knowledge_base": "mcp-apps", "artifact_id": artifact_id}
                    )
                    page = json.loads(viewed.content[0].text)["html"]
                    assert "Content-Security-Policy" in page and "<h1>Notes</h1>" in page

                    result = await client.call_tool(
                        "get_image",
                        {
                            "knowledge_base": "mcp-apps",
                            "node_id": "file:docs:images/diagram.png:branch=none",
                        },
                    )
                    assert not result.is_error, result
                    image = next(block for block in result.content if block.type == "image")
                    assert image.mime_type == "image/png"
                    assert base64.b64decode(image.data) == FIXTURE_IMAGE.read_bytes()
                    assert result.structured_content["relative_path"] == "images/diagram.png"

                    answer = await client.call_tool(
                        "ask_knowledge_base",
                        {
                            "knowledge_base": "mcp-apps",
                            "question": "show me the topology image",
                            "workflow": "simple",
                        },
                    )
                    assert not answer.is_error, answer
                    payload = json.loads(
                        next(block.text for block in answer.content if block.type == "text")
                    )
                    assert payload["route"]["visual"] == "image"
                    assert payload["figures"][0]["relative_path"] == "images/diagram.png"
    finally:
        app.state.engine.close()


def test_the_mounted_facade_shares_the_apps_vector_searcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib

    app_module = importlib.import_module("pheasant.api.app")
    from pheasant.mcp_server import server
    from tests.conftest import make_vector_engine

    engine = make_vector_engine(tmp_path)
    config = engine.config
    engine.close()
    handed: list[object] = []
    built: list[object] = []
    real_app, real_search = server.streamable_http_app, app_module.HybridSearch

    def spy(config, vector=None):
        handed.append(vector)
        return real_app(config, vector)

    def recording_search(*args, **kwargs):
        built.append(real_search(*args, **kwargs))
        return built[-1]

    monkeypatch.setattr(server, "streamable_http_app", spy)
    monkeypatch.setattr(app_module, "HybridSearch", recording_search)
    sentinel = object()
    assert server.create_mcp_tools(config, sentinel).searcher.vector is sentinel
    app = app_module.create_app(config=config)
    try:
        assert handed and handed[0] is not None, "the app handed MCP no vector searcher"
        assert handed[0] is built[0].vector, "MCP got a searcher of its own"
    finally:
        app.state.engine.close()
