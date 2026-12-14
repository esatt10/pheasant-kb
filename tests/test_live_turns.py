"""A live source asked over several turns, by the answer's depth.

A server whose search tool takes a cursor and answers with ``nextCursor`` is
asked again with that cursor, unchanged, while its pages add items, and each
source stops on its own rule: no cursor (``complete``), two pages adding
nothing (``no_new_evidence``), its turns (``budget``) or a page that failed
(``failed``, keeping the pages before it). A plain search asks once, and one
answer asks a (source, query) pair once.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.federation import arm, audit, client
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import live_sources

ITEMS = [
    {"id": f"DOC-{n}", "title": f"Runbook page {n}", "text": f"Failover step {n} of the runbook."}
    for n in range(1, 8)
]


def _paging_server(calls: list[dict], mode: dict) -> Any:
    from mcp.server.mcpserver import MCPServer

    server = MCPServer("wiki")

    @server.tool()
    def search_pages(query: str, limit: int = 3, cursor: str | None = None) -> dict:
        """Search pages by text."""

        calls.append({"query": query, "cursor": cursor})
        start = int(cursor or 0)
        if mode.get("fail_after") is not None and start >= mode["fail_after"]:
            raise RuntimeError("page store unavailable")
        if mode.get("repeat"):
            return {"items": ITEMS[:limit], "nextCursor": str(start + limit)}
        page = ITEMS[start : start + limit]
        answer: dict[str, Any] = {"items": page}
        if start + limit < len(ITEMS):
            answer["nextCursor"] = str(start + limit)
        return answer

    return server


@pytest.fixture
def region(tmp_path: Path) -> Any:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "readme.md").write_text("# Readme\n\nNothing about failover.\n", encoding="utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "turnskb",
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
    calls: list[dict] = []
    mode: dict = {}
    endpoint = f"inproc://wiki-{uuid.uuid4().hex[:8]}"
    client.register_in_process(endpoint, _paging_server(calls, mode))
    arm.reset_rate_limits()
    live_sources.invalidate()
    kb = config.knowledge_base_id
    live_sources.register(
        tools.services, name="wiki", endpoint=endpoint, kb_id=kb, live={"max_results": 3}
    )
    try:
        yield {"tools": tools, "kb": kb, "calls": calls, "mode": mode}
    finally:
        audit.WRITER.flush()
        client.unregister_in_process(endpoint)
        live_sources.invalidate()
        arm.reset_rate_limits()


def _query(region: dict, depth: str | None) -> arm.LiveQuery:
    query = live_sources.plan(region["tools"].services, region["kb"], "only")
    assert query is not None
    return query.pace(depth) if depth else query


def test_a_medium_answer_follows_the_cursor_until_the_source_says_it_is_done(
    region: dict,
) -> None:
    hits, report = _query(region, "medium").run("failover runbook", 3)

    assert [hit["item_id"] for hit in hits] == [item["id"] for item in ITEMS]
    assert [hit["rank"] for hit in hits] == list(range(len(ITEMS)))
    assert [call["cursor"] for call in region["calls"]] == [None, "3", "6"]
    entry = report[0]
    assert entry["turns"] == 3 and entry["stopped"] == "complete"
    assert entry["results"] == len(ITEMS)
    assert "more" not in entry
    audit.WRITER.flush()
    rows = audit.recent(region["tools"].services.state, region["kb"], "wiki")
    assert sorted(row["action"] for row in rows[:3]) == ["page", "page", "search"]


def test_a_short_answer_stops_at_its_turns_and_says_there_is_more(region: dict) -> None:
    hits, report = _query(region, "short").run("failover runbook", 3)

    assert len(region["calls"]) == 2
    assert len(hits) == 6
    assert report[0]["stopped"] == "budget"
    assert report[0]["more"] is True


def test_pages_that_add_nothing_new_stop_the_source(region: dict) -> None:
    region["mode"]["repeat"] = True

    hits, report = _query(region, "long").run("failover runbook", 3)

    assert len(hits) == 3
    assert len(region["calls"]) == 1 + arm.STALE_TURNS
    assert report[0]["stopped"] == "no_new_evidence"


def test_a_page_that_fails_keeps_the_pages_before_it(region: dict) -> None:
    region["mode"]["fail_after"] = 3

    hits, report = _query(region, "medium").run("failover runbook", 3)

    assert [hit["item_id"] for hit in hits] == ["DOC-1", "DOC-2", "DOC-3"]
    assert report[0]["outcome"] == "ok"
    assert report[0]["stopped"] == "failed"


def test_a_plain_search_asks_once_and_reports_as_before(region: dict) -> None:
    payload = region["tools"].search_context(region["kb"], "@wiki failover runbook")

    assert len(region["calls"]) == 1
    assert "turns" not in payload["live"][0]
    assert "stopped" not in payload["live"][0]


def test_one_answer_asks_a_source_the_same_words_once(region: dict) -> None:
    query = _query(region, "short")

    first, _ = query.run("failover runbook", 3)
    again, report = query.run("Failover   RUNBOOK", 3)

    assert len(region["calls"]) == 2  # the first search's two turns, nothing more
    assert [hit["item_id"] for hit in again] == [hit["item_id"] for hit in first]
    assert report[0]["cached"] is True
    summary = query.summary()["sources"][0]
    assert summary["calls"] == 1 and summary["cached"] == 1
    again[0]["title"] = "changed by a caller"
    third, _ = query.run("failover runbook", 3)
    assert third[0]["title"] != "changed by a caller"


def test_an_answer_is_paced_by_its_depth(region: dict) -> None:
    answer = region["tools"].ask_knowledge_base(
        region["kb"], "@wiki how does failover work", depth="medium"
    )

    source = answer["live"]["sources"][0]
    assert source["name"] == "wiki"
    assert source.get("turns", 0) >= 2, answer["live"]


def test_a_cursor_is_read_where_servers_put_it() -> None:
    assert arm.next_cursor({"nextCursor": "abc"}) == "abc"
    assert arm.next_cursor({"data": {"pageInfo": {"hasNextPage": True, "endCursor": "x"}}}) == "x"
    assert arm.next_cursor({"pageInfo": {"hasNextPage": False, "endCursor": "x"}}) is None
    assert arm.next_cursor({"nextCursor": ""}) is None
    assert arm.next_cursor(["a"]) is None
    assert arm.cursor_argument({"input_schema": {"properties": {"pageToken": {}}}}) == "pageToken"
    assert arm.cursor_argument({"input_schema": {"properties": {"query": {}}}}) is None
