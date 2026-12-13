"""Live sources end to end, against a real MCP server served in-process.

The server is an ``MCPServer`` registered under an ``inproc://`` endpoint
(``federation.client.register_in_process``), so every call goes through the
real MCP client and the real tool policy without a socket. It offers a search
tool, a fetch tool and a write tool; the write tool must never be called.

Held here: registration makes an ``@key``; the key scopes a search, a batch
query and an answer to that source on MCP and HTTP alike; ``live="exclude"``
and the region switch turn live search off; every call leaves a metric and an
audit row; a cited result can be kept and is then an indexed document; and a
region with no live source answers exactly as before.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.federation import arm, audit, client
from pheasant.mcp_server.tools import PheasantTools
from pheasant.search.criteria import source_of
from pheasant.services import live_sources
from pheasant.services.errors import InvalidRequest
from pheasant.services.live_errors import LiveKeyTaken, LiveSourcesOff
from pheasant.telemetry.metrics import REGISTRY, register_default_metrics

ISSUES = [
    {
        "id": "ENG-101",
        "title": "Login fails after password reset",
        "url": "https://linear.example/ENG-101",
        "description": "Users who reset a password see a login loop on the callback page.",
    },
    {
        "id": "ENG-102",
        "title": "Billing export is slow",
        "url": "https://linear.example/ENG-102",
        "description": "The monthly billing export takes ten minutes for large accounts.",
    },
]

CORPUS = {
    "guide/login.md": "# Login\n\nThe login page posts to the callback handler.\n",
    "guide/billing.md": "# Billing\n\nThe billing export runs nightly.\n",
}


def _linear_server(calls: list[str]) -> Any:
    from mcp.server.mcpserver import MCPServer

    server = MCPServer("linear")

    @server.tool()
    def search_issues(query: str, limit: int = 5) -> dict:
        """Search issues by text."""

        calls.append(f"search:{query}")
        words = [w for w in query.lower().split() if len(w) > 2]
        found = [
            issue
            for issue in ISSUES
            if any(w in (issue["title"] + issue["description"]).lower() for w in words)
        ]
        return {"issues": found[:limit]}

    @server.tool()
    def get_issue(id: str) -> dict:  # noqa: A002 - the server's own argument name
        """Read one issue."""

        calls.append(f"get:{id}")
        return next(issue for issue in ISSUES if issue["id"] == id)

    @server.tool()
    def delete_issue(id: str) -> dict:  # noqa: A002
        """Delete an issue."""

        calls.append(f"delete:{id}")
        return {"deleted": id}

    return server


@pytest.fixture
def region(tmp_path: Path) -> Any:
    workspace = tmp_path / "workspace"
    for relative, text in CORPUS.items():
        path = workspace / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "livekb",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "server": {"host": "127.0.0.1"},
            "storage": {"graph_snapshots": False},
            "sources": [
                {
                    "name": "docs",
                    "type": "markdown_folder",
                    "path": str(workspace),
                    "include": ["**/*.md"],
                }
            ],
        }
    )
    tools = PheasantTools(config)
    tools.engine.sync_source("docs", "full")
    calls: list[str] = []
    endpoint = f"inproc://linear-{uuid.uuid4().hex[:8]}"
    client.register_in_process(endpoint, _linear_server(calls))
    arm.reset_rate_limits()
    live_sources.invalidate()
    region = {
        "config": config,
        "tools": tools,
        "kb": config.knowledge_base_id,
        "endpoint": endpoint,
        "calls": calls,
        "workspace": workspace,
    }
    try:
        yield region
    finally:
        audit.WRITER.flush()
        client.unregister_in_process(endpoint)
        live_sources.invalidate()
        arm.reset_rate_limits()


def _add(region: dict, **extra: Any) -> dict:
    return region["tools"].live_sources(
        region["kb"], "add", name="linear", endpoint=region["endpoint"], **extra
    )


def _source(hit: dict) -> str:
    return str(source_of(hit))


def _live_hits(payload: dict) -> list[dict]:
    return [hit for hit in payload["results"] if hit.get("origin") == "live"]


def test_registration_makes_a_key_and_reports_the_write_tool_refused(region: dict) -> None:
    added = _add(region)

    assert added["registered"] is True
    assert added["key"] == "@linear"
    tools = {tool["name"]: tool for tool in added["probe"]["tools"]}
    assert added["probe"]["search_tool"] == "search_issues"
    assert added["probe"]["fetch_tool"] == "get_issue"
    assert tools["delete_issue"]["writes"] is True
    assert tools["delete_issue"]["allowed"] is False
    assert tools["search_issues"]["allowed"] is True
    listed = region["tools"].live_sources(region["kb"], "list")
    assert [row["key"] for row in listed["sources"]] == ["@linear"]


def test_a_key_cannot_shadow_a_keyword_or_another_source(region: dict) -> None:
    _add(region)
    tools, kb = region["tools"], region["kb"]

    with pytest.raises(LiveKeyTaken):
        tools.live_sources(kb, "add", name="other", endpoint=region["endpoint"], key="linear")
    with pytest.raises(LiveKeyTaken):
        tools.live_sources(kb, "add", name="tables", endpoint=region["endpoint"], key="table")
    with pytest.raises(InvalidRequest):
        tools.live_sources(kb, "add", name="docs", endpoint=region["endpoint"])


def test_the_key_scopes_a_search_to_the_live_source(region: dict) -> None:
    _add(region)
    payload = region["tools"].search_context(region["kb"], "@linear login reset")

    hits = _live_hits(payload)
    assert hits, payload
    assert {_source(hit) for hit in payload["results"]} == {"linear"}
    first = hits[0]
    assert first["item_id"] == "ENG-101"
    assert first["stored"] is False
    assert first["url"] == "https://linear.example/ENG-101"
    assert payload["live"][0]["name"] == "linear"
    assert payload["live"][0]["outcome"] == "ok"
    assert any(call.startswith("search:login reset") for call in region["calls"])
    assert not any(call.startswith("delete:") for call in region["calls"])


def test_an_unscoped_search_asks_live_sources_beside_the_index(region: dict) -> None:
    _add(region)
    payload = region["tools"].search_context(region["kb"], "login callback")

    sources = {_source(hit) for hit in payload["results"]}
    assert "docs" in sources and "linear" in sources
    assert payload["counts"]["live"] >= 1


def test_a_source_scope_names_a_live_source_like_any_other(region: dict) -> None:
    _add(region)
    tools, kb = region["tools"], region["kb"]

    scoped = tools.search_context(kb, "login", source_name="linear")
    assert {_source(hit) for hit in scoped["results"]} == {"linear"}
    local = tools.search_context(kb, "login", source_name="docs")
    assert "live" not in local
    assert {_source(hit) for hit in local["results"]} == {"docs"}


def test_live_exclude_and_the_region_switch_turn_live_search_off(region: dict) -> None:
    _add(region)
    tools, kb = region["tools"], region["kb"]

    excluded = tools.search_context(kb, "login", live="exclude")
    assert "live" not in excluded and not _live_hits(excluded)
    noted = tools.search_context(kb, "@nolive login")
    assert "live" not in noted and not _live_hits(noted)

    switched = tools.live_sources(kb, "off")
    assert switched["settings"]["enabled"] is False
    off = tools.search_context(kb, "login")
    assert "live" not in off and not _live_hits(off)
    with pytest.raises(LiveSourcesOff):
        tools.search_context(kb, "@linear login")
    assert tools.live_sources(kb, "on")["settings"]["enabled"] is True
    assert _live_hits(tools.search_context(kb, "@linear login"))


def test_exclude_by_default_asks_only_when_named(region: dict) -> None:
    _add(region)
    tools, kb = region["tools"], region["kb"]
    tools.live_sources(kb, "settings", options={"default": "exclude"})

    assert "live" not in tools.search_context(kb, "login")
    assert _live_hits(tools.search_context(kb, "login", live="include"))
    assert _live_hits(tools.search_context(kb, "@linear login"))
    only = tools.search_context(kb, "login", live="only")
    assert {_source(hit) for hit in only["results"]} == {"linear"}


def test_every_call_leaves_a_metric_and_an_audit_row(region: dict) -> None:
    register_default_metrics("test")
    _add(region)
    before = REGISTRY.value("pheasant_live_calls_total", source="linear", outcome="ok") or 0.0

    region["tools"].search_context(region["kb"], "@linear billing export")

    after = REGISTRY.value("pheasant_live_calls_total", source="linear", outcome="ok") or 0.0
    assert after == before + 1
    rows = audit.recent(region["tools"].services.state, region["kb"], "linear")
    assert rows and rows[0]["action"] == "search"
    assert rows[0]["tool"] == "search_issues"
    assert rows[0]["outcome"] == "ok"
    assert rows[0]["results"] >= 1
    assert rows[0]["query_sha256"]
    described = region["tools"].live_sources(region["kb"], "describe", name="linear")
    assert described["calls"]["calls_24h"] >= 1


def test_an_unreachable_source_is_reported_and_the_search_still_answers(region: dict) -> None:
    _add(region)
    client.unregister_in_process(region["endpoint"])
    client.forget_tools()

    payload = region["tools"].search_context(region["kb"], "login callback")

    assert {_source(hit) for hit in payload["results"]} == {"docs"}
    assert payload["live"][0]["outcome"] != "ok"


def test_a_batch_query_keyed_to_a_source_asks_it_alone(region: dict) -> None:
    _add(region)
    payload = region["tools"].search_context_batch(
        region["kb"], ["@linear login reset", "billing export"], live="exclude"
    )

    assert payload.get("live"), payload
    linear_ids = {hit.get("item_id") for hit in payload["results"] if hit.get("origin") == "live"}
    assert "ENG-101" in linear_ids
    assert sum(1 for call in region["calls"] if call.startswith("search:")) == 1


def test_a_region_with_no_live_source_answers_as_before(region: dict) -> None:
    payload = region["tools"].search_context(region["kb"], "login callback")

    assert "live" not in payload
    assert "live" not in payload["counts"]
    assert not region["calls"]
    assert region["tools"].live_sources(region["kb"], "list")["sources"] == []


def test_a_live_passage_is_cited_as_live(region: dict) -> None:
    _add(region)
    answer = region["tools"].ask_knowledge_base(region["kb"], "@linear why does login fail")

    citations = answer.get("citations") or []
    live = [c for c in citations if c.get("origin") == "live"]
    assert live, answer
    assert live[0]["item_id"]
    assert answer["live"]["sources"][0]["name"] == "linear"
    assert answer["live"]["sources"][0]["calls"] >= 1


def test_keeping_a_result_makes_it_an_indexed_document(region: dict) -> None:
    _add(region)
    tools, kb = region["tools"], region["kb"]

    kept = tools.live_sources(kb, "keep", name="linear", item_id="ENG-101")
    assert kept["kept"]["item_id"] == "ENG-101"
    assert "get:ENG-101" in region["calls"]
    tools.engine.sync_source("linear", "incremental")
    stored = tools.search_context(kb, "password reset login loop", live="exclude")
    paths = {hit.get("relative_path") for hit in stored["results"] if _source(hit) == "linear"}
    assert kept["relative_path"] in paths

    tools.live_sources(kb, "forget", name="linear", item_id="ENG-101")
    tools.engine.sync_source("linear", "incremental")
    after = tools.search_context(kb, "password reset login loop", live="exclude")
    assert not [hit for hit in after["results"] if _source(hit) == "linear"]


def test_a_live_only_source_keeps_nothing(region: dict) -> None:
    _add(region, options={"mode": "live"})
    with pytest.raises(InvalidRequest):
        region["tools"].live_sources(region["kb"], "keep", name="linear", item_id="ENG-101")


def test_describe_source_says_it_is_live_and_names_its_key(region: dict) -> None:
    _add(region)
    described = region["tools"].describe_source(region["kb"], "linear")

    block = described.get("live") or described.get("source", {}).get("live")
    assert block, described
    assert block["key"] == "@linear"


def test_http_and_mcp_list_register_and_search_alike(region: dict) -> None:
    config = region["config"]
    http = TestClient(create_app(config, config_path=None))

    registered = http.post("/live-sources", json={"name": "linear", "endpoint": region["endpoint"]})
    assert registered.status_code == 200, registered.text
    assert registered.json()["key"] == "@linear"
    listed = http.get("/live-sources").json()
    mcp = region["tools"].live_sources(region["kb"], "list")
    assert [row["key"] for row in listed["sources"]] == [row["key"] for row in mcp["sources"]]

    searched = http.post("/search", json={"query": "@linear login reset"})
    assert searched.status_code == 200, searched.text
    assert _live_hits(searched.json())

    status = http.get("/assistant/status")
    assert status.status_code == 200, status.text
    rows = {row["keyword"]: row for row in status.json()["keywords"]}
    assert rows["@linear"]["kind"] == "live_source"

    taken = http.post(
        "/live-sources", json={"name": "other", "endpoint": region["endpoint"], "key": "linear"}
    )
    assert taken.status_code == 409
    assert "LIVE_KEY_TAKEN" in taken.text
    switched = http.put("/live-sources/settings", json={"enabled": False})
    assert switched.status_code == 200 and switched.json()["settings"]["enabled"] is False
    refused = http.post("/search", json={"query": "@linear login"})
    assert refused.status_code == 409
    assert "LIVE_SOURCES_OFF" in refused.text
