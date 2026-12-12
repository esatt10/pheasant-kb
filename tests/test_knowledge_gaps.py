"""The knowledge gaps queue: questions the region could not answer, worked
until a document answers them.

Held here: grouping (several wordings are one gap, and a second scan of the
same ledger changes nothing), the close rule (only a re-ask after a sync that
finds a *new* document closes a gap, and an untouched corpus asks nothing),
rejection (reopens only when demand doubles), masking of a cause the caller
may not see, and that HTTP and MCP give one answer and one refusal.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.artifacts import gap_recheck, gaps
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import gap_store
from pheasant.services.errors import ServiceError
from pheasant.sync import post_sync
from pheasant.telemetry.interactions import COLUMNS, INSERT_SQL

pytestmark = pytest.mark.module_database

CORPUS = {
    "guide/deploy.md": (
        "# Deployment guide\n\nStart the stack with docker compose and open the "
        "web interface on port 8765.\n"
    ),
    "guide/search.md": (
        "# Search internals\n\nHybrid retrieval fuses the text, vector and graph "
        "arms with reciprocal rank fusion.\n"
    ),
}

ANSWER = (
    "# Webhook signing\n\nTo rotate the webhook signing secret, open Settings, "
    "choose Webhooks and press Rotate secret. Receivers accept the previous "
    "signing secret for one hour after rotation.\n"
)

QUESTIONS = (
    "how do I rotate the webhook signing secret",
    "rotate webhook signing secret",
    "webhook signing secret rotation steps",
)


def _config(root: Path, workspace: Path, **extra: Any) -> PheasantConfig:
    data: dict[str, Any] = {
        "pheasant": {
            "name": "gaps",
            "defaults": "standalone",
            "state_path": str(root / "state"),
            "workspace_root": str(workspace),
            "exports_path": str(root / "exports"),
        },
        "server": {"host": "127.0.0.1"},
        "storage": {"graph_snapshots": False},
        "observability": {"interactions": {"enabled": True}},
        "memory": {"gaps": {"enabled": True}},
        "sources": [
            {
                "name": "docs",
                "type": "markdown_folder",
                "path": str(workspace),
                "include": ["**/*.md"],
            }
        ],
    }
    for key, value in extra.items():
        data.setdefault(key, {}).update(value)
    return PheasantConfig.model_validate(data)


def _region(root: Path, **extra: Any) -> dict[str, Any]:
    workspace = root / "workspace"
    for relative, text in CORPUS.items():
        path = workspace / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    config = _config(root, workspace, **extra)
    tools = PheasantTools(config)
    tools.engine.sync_source("docs", "full")
    client = TestClient(create_app(config, config_path=root / "pheasant.yaml"))
    return {"config": config, "tools": tools, "client": client, "workspace": workspace}


@pytest.fixture
def region(tmp_path: Path) -> dict[str, Any]:
    return _region(tmp_path)


def _observe(
    tools: PheasantTools,
    question: str,
    *,
    principal: str = "dana",
    session: str | None = None,
    answer: dict[str, Any] | None = None,
    result_count: int = 0,
    modality: str = "mcp",
    at: str | None = None,
) -> str:
    """One ledger row, written the way the observation plane writes it."""

    row_id = uuid.uuid4().hex
    attributes = {"answer": answer} if answer is not None else {}
    values = {
        "id": row_id,
        "kb_id": tools.config.pheasant.name,
        "trace_id": uuid.uuid4().hex,
        "span_id": uuid.uuid4().hex[:16],
        "parent_span_id": None,
        "modality": modality,
        "operation": "ask_knowledge_base" if answer is not None else "search_context",
        "principal": principal,
        "session_id": session or uuid.uuid4().hex,
        "client_id": None,
        "started_at": at or gaps.iso(gaps.utc_now()),
        "duration_ms": 12.0,
        "status": "ok",
        "query_text": question,
        "answer_text": None,
        "criteria_json": "{}",
        "result_ids_json": "[]",
        "result_paths_json": "[]",
        "result_count": result_count,
        "top_score": None,
        "attributes_json": json.dumps(attributes),
        "schema_version": 1,
    }
    tools.state.execute(INSERT_SQL, tuple(values[column] for column in COLUMNS))
    return row_id


def _scan(region: dict[str, Any]) -> gaps.ScanReport:
    tools = region["tools"]
    return gaps.scan(
        region["config"],
        tools.state,
        tools.config.pheasant.name,
        searcher=tools.engine.region_searcher(),
    )


def _ask_three_ways(tools: PheasantTools) -> None:
    for number, question in enumerate(QUESTIONS):
        _observe(tools, question, principal=f"user{number}")


# --- grouping -----------------------------------------------------------------


def test_wordings_of_one_question_are_one_gap_and_a_second_scan_changes_nothing(region):
    tools = region["tools"]
    _ask_three_ways(tools)
    _observe(tools, "where is the deployment guide", result_count=4)  # answered

    first = _scan(region)
    assert first.enabled and first.created == 1 and first.asks == 3

    listed = tools.list_gaps("gaps")
    assert listed["total"] == 1
    gap = listed["gaps"][0]
    assert gap["demand"]["asks"] == 3
    assert gap["demand"]["sessions"] == 3
    assert gap["cause"] == "missing"
    assert gap["status"] == "open"

    second = _scan(region)
    assert second.created == 0
    again = tools.list_gaps("gaps")
    assert again["gaps"][0]["demand"] == gap["demand"]


def test_an_answer_that_cited_nothing_is_a_gap_and_a_diagram_is_not(region):
    tools = region["tools"]
    _observe(tools, QUESTIONS[0], answer={"citations": 0, "route": {"intent": "procedural"}})
    _observe(tools, "draw the release pipeline", answer={"citations": 0}, result_count=0)
    _observe(
        tools,
        "list all sources",
        answer={"citations": 0, "route": {"intent": "inventory"}},
    )
    _scan(region)
    questions = [g["question"] for g in tools.list_gaps("gaps")["gaps"]]
    assert QUESTIONS[0] in questions
    assert "list all sources" not in questions


# --- closing on evidence ------------------------------------------------------


def test_a_gap_closes_only_when_a_sync_brings_a_document_that_answers_it(region):
    tools = region["tools"]
    _ask_three_ways(tools)
    _scan(region)
    gap_id = tools.list_gaps("gaps")["gaps"][0]["id"]

    # An untouched corpus: the sync indexes nothing and asks nothing again.
    tools.engine.sync_source("docs", "incremental")
    unchanged = gap_store.get(tools.state, "gaps", gap_id)
    assert unchanged["status"] == "open" and int(unchanged["recheck_count"]) == 0

    (region["workspace"] / "guide" / "webhooks.md").write_text(ANSWER, encoding="utf-8")
    tools.engine.sync_source("docs", "incremental")

    closed = tools.describe_gap("gaps", gap_id)
    assert closed["status"] == "closed"
    assert closed["resolution"]["path"] == "guide/webhooks.md"
    assert closed["resolution"]["by"] == "re-ask"
    assert any(event["action"] == "closed" for event in closed["history"])
    assert tools.list_gaps("gaps")["total"] == 0


def _event_ids(state: Any) -> set[str]:
    return {str(row["id"]) for row in state.rows("SELECT id FROM sync_events")}


def _changes_since(state: Any, seen: set[str]) -> list[Any]:
    """Finished syncs read the way a cursor over `sync_events` reads them."""

    class Change:
        def __init__(self, row: dict[str, Any]):
            self.source_id = row["source_id"]
            self.status = str(row["status"])
            self.details = json.loads(row["details_json"] or "{}")

        @property
        def changed_content(self) -> bool:
            details = self.details
            return bool(details.get("indexed_artifacts") or details.get("removed_artifacts"))

    rows = state.rows(
        "SELECT id, source_id, status, details_json FROM sync_events "
        "WHERE event_type='sync.completed' ORDER BY finished_at, id"
    )
    return [Change(row) for row in rows if str(row["id"]) not in seen]


def test_finished_syncs_read_from_the_event_log_close_a_gap_the_same_way(region, monkeypatch):
    # The engine hook off: only the event-driven entry point can close it.
    monkeypatch.setattr(post_sync, "BUILTIN", ())
    tools = region["tools"]
    _ask_three_ways(tools)
    _scan(region)
    gap_id = tools.list_gaps("gaps")["gaps"][0]["id"]
    seen = _event_ids(tools.state)
    searcher = tools.engine.region_searcher()

    tools.engine.sync_source("docs", "incremental")
    unchanged = gap_recheck.after_changes(
        region["config"], tools.state, "gaps", searcher, _changes_since(tools.state, seen)
    )
    assert unchanged["checked"] == 0  # a sync that changed nothing asks nothing
    seen = _event_ids(tools.state)

    (region["workspace"] / "guide" / "webhooks.md").write_text(ANSWER, encoding="utf-8")
    tools.engine.sync_source("docs", "incremental")
    assert tools.describe_gap("gaps", gap_id)["status"] == "open"

    outcome = gap_recheck.after_changes(
        region["config"], tools.state, "gaps", searcher, _changes_since(tools.state, seen)
    )
    assert outcome["closed"] == 1
    closed = tools.describe_gap("gaps", gap_id)
    assert closed["status"] == "closed"
    assert closed["resolution"]["path"] == "guide/webhooks.md"


def test_a_fix_is_not_a_close_until_the_reask_finds_it(region):
    tools = region["tools"]
    _ask_three_ways(tools)
    _scan(region)
    gap_id = tools.list_gaps("gaps")["gaps"][0]["id"]

    fixed = tools.update_gap("gaps", gap_id, "fix_applied", note="wrote the page")
    assert fixed["gap"]["status"] == "fix_applied"

    nothing = tools.recheck_gap("gaps", gap_id)
    assert nothing["closed"] is False
    assert nothing["gap"]["status"] == "fix_applied"
    assert nothing["gap"]["recheck_count"] == 1

    (region["workspace"] / "guide" / "webhooks.md").write_text(ANSWER, encoding="utf-8")
    tools.engine.sync_source("docs", "incremental")
    assert tools.describe_gap("gaps", gap_id)["status"] == "closed"


def test_a_closed_gap_reopens_when_it_is_asked_again(region):
    tools = region["tools"]
    _ask_three_ways(tools)
    _scan(region)
    gap_id = tools.list_gaps("gaps")["gaps"][0]["id"]
    (region["workspace"] / "guide" / "webhooks.md").write_text(ANSWER, encoding="utf-8")
    tools.engine.sync_source("docs", "incremental")
    assert tools.describe_gap("gaps", gap_id)["status"] == "closed"

    _observe(tools, QUESTIONS[1], principal="erin")
    _scan(region)
    assert tools.describe_gap("gaps", gap_id)["status"] == "open"


# --- rejection ----------------------------------------------------------------


def test_reject_needs_a_reason_and_reopens_only_when_demand_doubles(region):
    tools = region["tools"]
    _ask_three_ways(tools)
    _scan(region)
    gap_id = tools.list_gaps("gaps")["gaps"][0]["id"]

    with pytest.raises(ServiceError, match="reason"):
        tools.update_gap("gaps", gap_id, "reject")
    rejected = tools.update_gap("gaps", gap_id, "reject", reason="out of scope")
    assert rejected["gap"]["status"] == "rejected"

    for number in range(2):
        _observe(tools, QUESTIONS[number], principal=f"late{number}")
    _scan(region)
    assert tools.describe_gap("gaps", gap_id)["status"] == "rejected"

    for number in range(2):
        _observe(tools, QUESTIONS[2], principal=f"later{number}")
    _scan(region)
    assert tools.describe_gap("gaps", gap_id)["status"] == "open"


# --- feedback -----------------------------------------------------------------


def test_marking_an_answer_unanswered_opens_its_gap_at_once(region):
    tools, client = region["tools"], region["client"]
    row = _observe(tools, QUESTIONS[0], answer={"citations": 2}, result_count=2)

    response = client.post(f"/interactions/{row}/feedback", json={"reason": "wrong page"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["recorded"] is True and body["new_gap"] is True
    assert body["gap"]["question"] == QUESTIONS[0]
    assert body["gap"]["demand"]["signals"] == {"not_answered": 1}

    again = tools.mark_unanswered("gaps", question=QUESTIONS[1])
    assert again["gap"]["id"] == body["gap"]["id"]
    assert again["new_gap"] is False


def test_a_mark_with_no_question_is_refused_on_both_surfaces(region):
    tools, client = region["tools"], region["client"]
    response = client.post("/interactions/nothing/feedback", json={})
    assert response.status_code == 422
    with pytest.raises(ServiceError) as raised:
        tools.mark_unanswered("gaps", interaction_id="nothing")
    assert str(raised.value) in response.text


# --- surfaces -----------------------------------------------------------------


def test_http_and_mcp_list_and_describe_the_same_gaps(region):
    tools, client = region["tools"], region["client"]
    _ask_three_ways(tools)
    _scan(region)

    over_http = client.get("/gaps").json()
    over_mcp = tools.list_gaps("gaps")
    assert over_http == over_mcp

    gap_id = over_mcp["gaps"][0]["id"]
    detail_http = client.get(f"/gaps/{gap_id}").json()
    assert detail_http == tools.describe_gap("gaps", gap_id)
    assert {ask["question"] for ask in detail_http["asks"]} == set(QUESTIONS)
    assert "assign" in detail_http["actions"]

    assigned = client.post(f"/gaps/{gap_id}/actions", json={"action": "assign", "owner": "evan"})
    assert assigned.status_code == 200, assigned.text
    assert tools.describe_gap("gaps", gap_id)["owner"] == "evan"


def test_an_unknown_gap_is_refused_the_same_way_on_both_surfaces(region):
    tools, client = region["tools"], region["client"]
    response = client.get("/gaps/gap_nope")
    assert response.status_code == 404
    with pytest.raises(ServiceError) as raised:
        tools.describe_gap("gaps", "gap_nope")
    assert raised.value.code == "UNKNOWN_GAP"
    assert str(raised.value) in response.text


def test_the_mcp_server_registers_the_gap_tools(region):
    from pheasant.mcp_server.server import create_mcp_server

    mcp = create_mcp_server(region["config"])
    names = {tool.name for tool in mcp._tool_manager.list_tools()}
    assert {"list_gaps", "describe_gap", "update_gap", "recheck_gap", "mark_unanswered"} <= names


# --- off ----------------------------------------------------------------------


def test_with_the_ledger_off_the_queue_says_why_and_refuses_work(tmp_path):
    region = _region(tmp_path, observability={"interactions": {"enabled": False}})
    tools, client = region["tools"], region["client"]
    listed = client.get("/gaps").json()
    assert listed["enabled"] is False
    assert "interaction ledger" in listed["reason"]
    assert listed["gaps"] == []
    refused = client.post("/interactions/x/feedback", json={"question": QUESTIONS[0]})
    assert refused.status_code == 409
    assert refused.json()["code"] == "KNOWLEDGE_GAPS_DISABLED"
    assert not gaps.scan(region["config"], tools.state, "gaps").enabled


def test_the_post_sync_reask_never_runs_with_the_queue_off(tmp_path, monkeypatch):
    region = _region(tmp_path, memory={"gaps": {"enabled": False}})
    called: list[str] = []
    monkeypatch.setattr(gap_recheck, "recheck", lambda *a, **k: called.append("x"))
    (region["workspace"] / "guide" / "webhooks.md").write_text(ANSWER, encoding="utf-8")
    region["tools"].engine.sync_source("docs", "incremental")
    assert called == []


# --- visibility ---------------------------------------------------------------


def test_a_not_visible_cause_is_shown_as_missing_to_anyone_but_an_admin(region):
    from pheasant.security.identity import Identity, bind_identity, reset_identity

    tools = region["tools"]
    _ask_three_ways(tools)
    _scan(region)
    gap_id = tools.list_gaps("gaps")["gaps"][0]["id"]
    gap_store.update(
        tools.state,
        "gaps",
        gap_id,
        cause="not_visible",
        cause_detail={"documents": [{"source": "docs", "path": "secret/plan.md"}]},
    )

    reader = Identity(
        principal="reader",
        method="token",
        roles=("Reader",),
        permissions=("knowledge.use",),
    )
    token = bind_identity(reader)
    try:
        seen = tools.describe_gap("gaps", gap_id)
    finally:
        reset_identity(token)
    assert seen["cause"] == "missing"
    assert seen["cause_detail"] == {}
    assert seen["actions"] == []

    admin_view = tools.describe_gap("gaps", gap_id)  # no identity: the operator
    assert admin_view["cause"] == "not_visible"
    assert admin_view["cause_detail"]["documents"][0]["path"] == "secret/plan.md"
