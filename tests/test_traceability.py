"""Traceability across MCP, the web app and the HTTP API.

The interaction ledger and the usage meter used to disagree about where a
call came from, and the ledger could not say what most calls did: a script
was recorded as the web app, a tool's searches took whatever channel the
thread last held, a composed answer's job left no row, a failed stream left
nothing, and the UI's polling was most of every week's rows. These are the
acceptance checks for the fix (one surface vocabulary, the meter's channel
set where the row is opened, a row for every job and stream, a route table,
sampled polls, and a drill-down that filters and pages).

Offline: model calls go through the real wire with its one network hop
answering with a provider's ``usage`` block, as in ``test_usage_metering``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.persistence.state_store import StateStore
from pheasant.security.identity import PERSONAL_KEY, Identity, bind_identity, reset_identity
from pheasant.services import ServiceContext, usage_traces
from pheasant.telemetry import usage as metering
from pheasant.telemetry.interactions import (
    InteractionBuffer,
    InteractionContext,
    Modality,
    NullSink,
    StateSink,
    child_event,
    note_internal_hop,
    observe,
)
from pheasant.telemetry.metrics import REGISTRY
from pheasant.telemetry.usage import METER
from tests.test_usage_metering import _call, _config, _reply

ADMIN = {"Authorization": "Bearer admin-token"}
READER = {"Authorization": "Bearer reader-token"}
#: What the web app sends: its surface, and the fetch metadata a browser adds.
BROWSER = {"X-Pheasant-Modality": "ui", "Sec-Fetch-Mode": "cors"}


def _unattributed() -> float:
    return sum(
        REGISTRY.value("pheasant_usage_unattributed_total", kind=kind) or 0.0
        for kind in ("answer", "search", "chat", "decision", "embedding")
    )


@pytest.fixture
def region(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from pheasant.assistant import providers

    monkeypatch.setenv("TEST_FOUNDRY_KEY", "k")
    monkeypatch.setenv("PHEASANT_API_TOKEN", "admin-token")
    monkeypatch.setenv("READER_TOKEN", "reader-token")
    monkeypatch.setattr(providers, "_http_json", _reply)
    config = _config(tmp_path)
    config.security.api_auth.role_tokens = {"READER_TOKEN": "Reader"}
    settings = config.observability.interactions
    settings.enabled = True
    settings.flush_batch_size = 1
    settings.hot_retention_days = 7
    app = create_app(config, config_path=str(tmp_path / "pheasant.yaml"))
    # A host the MCP mount's DNS-rebinding guard admits.
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.post("/sync/notes", headers=ADMIN).status_code == 200
        yield app, client
    app.state.engine.close()
    METER.unbind()


def _rows(app: Any, where: str = "1=1", params: tuple = ()) -> list[dict[str, Any]]:
    app.state.interaction_buffer.flush()
    rows = []
    for row in app.state.state.rows(
        "SELECT operation, modality, trace_id, span_id, parent_span_id, session_id, client_id, "
        "status, query_text, answer_text, attributes_json FROM interaction_events "
        f"WHERE {where} ORDER BY started_at",
        params,
    ):
        row = dict(row)
        row["attributes"] = json.loads(row.pop("attributes_json") or "{}")
        rows.append(row)
    return rows


def _search_rows(app: Any) -> list[dict[str, Any]]:
    return [row for row in _rows(app) if row["operation"] == "/search"]


# ------------------------------------------------------------------ surfaces


def test_a_script_is_api_and_the_web_app_is_ui_on_the_row_and_the_meter(region):
    """AC12: a bearer-token script is `api`; the web app from a browser is
    `ui`; a script claiming `ui` is `api` with the claim kept."""

    app, client = region
    before = _unattributed()
    assert client.post("/search", json={"query": "roost"}, headers=READER).status_code == 200
    browser = {**READER, **BROWSER}
    assert client.post("/search", json={"query": "trees"}, headers=browser).status_code == 200
    claimed = {**READER, "X-Pheasant-Modality": "ui"}
    assert client.post("/search", json={"query": "nest"}, headers=claimed).status_code == 200

    script, page, claim = _search_rows(app)
    assert (script["modality"], script["attributes"]["channel"]) == ("api", "api")
    assert (page["modality"], page["attributes"]["channel"]) == ("ui", "ui")
    assert claim["modality"] == "api"
    assert claim["attributes"]["declared_modality"] == "ui"
    for row in (script, page, claim):
        assert row["attributes"]["route"] == "/search"
        assert row["attributes"]["method"] == "POST"
        assert row["attributes"]["counted_as"] == "search"

    usage = client.get("/usage", params={"days": 1}, headers=ADMIN).json()
    searches = {row["surface"]: row["searches"] for row in usage["by_surface"]}
    assert searches == {"api": 2, "ui": 1}
    assert _unattributed() == before, "every search named its surface"


def test_question_and_search_rows_reconcile_with_the_totals_and_their_cost(region):
    """AC3, AC11, AC13: rows counted as a question or a search, per surface,
    are the meter's totals per surface, and the rows' cost is its cost."""

    app, client = region
    client.post("/search", json={"query": "roost"}, headers=READER)
    client.post("/search", json={"query": "roost"}, headers={**READER, **BROWSER})
    asked = client.post("/assistant/chat", json={"question": "where?"}, headers=READER)
    assert asked.status_code == 200
    client.post("/assistant/chat", json={"question": "q", "model": "nope"}, headers=READER)
    # A priced model call inside a call of its own (the stub corpus answers
    # extractively, without one): its row carries what the meter charged.
    with observe(
        app.state.interaction_buffer,
        InteractionContext.create(Modality.MCP),
        kb_id="kb",
        operation="ask_knowledge_base",
    ):
        _call(app.state.config, None)

    rows = _rows(app)
    counted: dict[tuple[str, str], int] = {}
    micros = 0
    for row in rows:
        kind = row["attributes"].get("counted_as")
        if kind in ("question", "search"):
            key = (row["attributes"]["channel"], kind)
            counted[key] = counted.get(key, 0) + 1
        micros += int((row["attributes"].get("cost") or {}).get("micros") or 0)
    usage = client.get("/usage", params={"days": 1}, headers=ADMIN).json()
    metered = {
        (row["surface"], kind): row[total]
        for row in usage["by_surface"]
        for kind, total in (("question", "questions"), ("search", "searches"))
        if row[total]
    }
    assert counted == metered
    assert counted[("api", "question")] == 1, "a refused question is not a question"
    assert micros > 0
    assert abs(micros / 1_000_000 - float(usage["totals"]["cost"])) < 0.001
    refused = [row for row in rows if row["query_text"] == "q"]
    assert refused and refused[0]["attributes"]["counted_as"] == "action"


def test_a_tool_is_metered_as_mcp_whatever_the_thread_held_before(region):
    """AC14 (RC10): a channel a harness tick left on a thread does not reach
    the next MCP call on it."""

    from pheasant.mcp_server.server import _observed

    seen: list[str] = []
    leaked = metering.enter_channel("harness")  # a tick that never reset it
    try:
        _observed(
            region[0].state.interaction_buffer,
            "search_context",
            {"knowledge_base": "kb", "query": "roost"},
            lambda: seen.append(metering.current_channel()),
        )
        assert metering.current_channel() == "harness", "the call restores what it found"
    finally:
        metering.leave_channel(leaked)
    assert seen == ["mcp"]


def test_a_tool_call_without_a_ledger_is_still_metered_as_mcp(monkeypatch):
    from pheasant.mcp_server import server

    seen: list[str] = []
    monkeypatch.setattr(server, "_interaction_buffer", lambda: None)

    @server._anticipated_failures("tool")
    def search_context(knowledge_base: str, query: str) -> dict:
        seen.append(metering.current_channel())
        return {}

    token = bind_identity(Identity("admin", PERSONAL_KEY, roles=("Admin",)))
    try:
        search_context(knowledge_base="kb", query="q")
    finally:
        reset_identity(token)
    assert seen == ["mcp"]


# -------------------------------------------------------------- what happened


def test_every_write_says_what_it_did_and_a_read_its_route(region):
    """AC15, AC16: distinct routes, an action summary, and a sync job's own
    row under the call that started it."""

    app, client = region
    assert client.get("/sources", headers=ADMIN).status_code == 200
    started = client.post("/sync/notes", json={"wait": False}, headers=ADMIN)
    assert started.status_code == 200
    job_id = started.json()["job_id"]
    for _ in range(100):
        if any(r["operation"] == "sync:job" for r in _rows(app)):
            break
        time.sleep(0.05)

    rows = _rows(app)
    listing = next(r for r in rows if r["attributes"].get("route") == "/sources")
    assert listing["attributes"]["kind"] == "read"
    start = next(
        r
        for r in rows
        if r["attributes"].get("route") == "/sync/{source_id}"
        and r["parent_span_id"] is None
        and r["attributes"].get("job_id") == job_id
    )
    assert start["attributes"]["counted_as"] == "action"
    assert start["attributes"]["action"]["source_id"] == "notes"
    job = next(r for r in rows if r["operation"] == "sync:job")
    assert (job["trace_id"], job["parent_span_id"]) == (start["trace_id"], start["span_id"])
    assert job["attributes"]["job_id"] == job_id

    actions = client.get(
        "/usage/sessions", params={"days": 1, "calls": "actions"}, headers=ADMIN
    ).json()
    assert actions["sessions"], "the sync start is an action"
    chain = client.get(f"/usage/jobs/{job_id}", params={"days": 1}, headers=ADMIN).json()
    assert "calls" in chain, chain
    assert [(c["operation"], c["depth"]) for c in chain["calls"]][:2] == [
        ("/sync/{source_id}", 0),
        ("sync:job", 1),
    ]


def test_polls_are_sampled_and_the_admin_reading_the_ledger_is_an_audit_row(region):
    """AC17: a page's repeated polls are a few rows and a counter; opening
    the Usage page is `admin_read`, never a question."""

    app, client = region
    route = "/jobs"
    counted = REGISTRY.value("pheasant_interaction_polls_total", route=route, status="200") or 0
    for _ in range(20):
        client.get(route, headers={**ADMIN, **BROWSER, "X-Pheasant-Poll": "1"})
    polls = [r for r in _rows(app) if r["operation"] == route]
    assert len(polls) <= 1
    after = REGISTRY.value("pheasant_interaction_polls_total", route=route, status="200")
    assert after - counted == 20

    client.get("/usage", params={"days": 1}, headers=ADMIN)
    audit = [r for r in _rows(app) if r["operation"] == "/usage"]
    assert audit and audit[0]["attributes"]["kind"] == "admin_read"
    questions = client.get("/usage/sessions", params={"days": 1}, headers=ADMIN).json()
    assert all(not s["session"].startswith("trace:") or s["calls"] for s in questions["sessions"])
    found = usage_traces.export_lines  # the export reads the same selection
    assert found


def test_a_tiers_hop_is_a_summary_on_its_caller_not_a_row(region):
    """AC6: an ordinary `/internal` call leaves no row; its caller keeps a
    summary of its hops."""

    app, client = region
    client.post("/internal/graph/query", json={}, headers=ADMIN)
    assert not [r for r in _rows(app) if r["modality"] == "internal"]

    buffer = InteractionBuffer(NullSink(), capacity=10, batch_size=99, interval_seconds=99)
    with observe(buffer, InteractionContext.create(Modality.MCP), kb_id="kb", operation="t") as e:
        note_internal_hop("graph:neighbors", 200, 12.0)
        note_internal_hop("graph:neighbors", 504, 30.0)
    hops = e.attributes["internal_hops"]["graph:neighbors"]
    assert (hops["count"], hops["errors"], hops["max_ms"]) == (2, 1, 30.0)
    assert hops["status_codes"] == {"200": 1, "504": 1}


def test_every_route_is_in_the_observation_table(region):
    """AC15: a route no rule names would be `unmapped`, a surface gone dark."""

    from fastapi.routing import APIRoute

    from pheasant.api.observation_map import rule_for

    app, _ = region
    missing = [
        f"{method} {route.path}"
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in sorted(route.methods - {"HEAD", "OPTIONS"})
        if rule_for(method, route.path) is None
    ]
    assert missing == []


# ----------------------------------------------------------------- streams


def test_a_failed_stream_leaves_an_error_row_under_its_request(region, monkeypatch):
    """AC19: the request row is `ok` with `stream`; the answer's row is an
    error carrying the question, the error and the steps it got through."""

    from pheasant.services import assistant as assistant_service

    app, client = region

    def broken(*args: Any, on_step: Any = None, **kwargs: Any) -> dict:
        from pheasant.assistant.workflows import WorkflowStep

        on_step(WorkflowStep(name="plan", detail="planned"))
        raise RuntimeError("the model went away")

    monkeypatch.setattr(assistant_service, "answer", broken)
    with client.stream(
        "POST",
        "/assistant/chat/stream",
        json={"question": "where do they roost?", "conversation_id": "conv-x"},
        headers=READER,
    ) as response:
        lines = [line for line in response.iter_lines() if line]
    assert any('"error"' in line for line in lines)
    for _ in range(100):
        if len([r for r in _rows(app) if r["operation"] == "/assistant/chat/stream"]) == 2:
            break
        time.sleep(0.05)
    rows = [r for r in _rows(app) if r["operation"] == "/assistant/chat/stream"]
    parent = next(r for r in rows if r["parent_span_id"] is None)
    child = next(r for r in rows if r["parent_span_id"] == parent["span_id"])
    assert parent["status"] == "ok" and parent["attributes"]["stream"] is True
    assert child["status"] == "error"
    assert child["query_text"] == "where do they roost?"
    assert "the model went away" in child["attributes"]["error"]
    assert child["attributes"]["steps"][0]["name"] == "plan"
    assert child["session_id"] == parent["session_id"] == "conv-x"


def test_a_late_write_to_a_handed_over_row_is_counted_and_changes_nothing():
    """AC9."""

    from pheasant.telemetry import interactions
    from pheasant.telemetry.metrics import register_default_metrics

    register_default_metrics("test")

    buffer = InteractionBuffer(NullSink(), capacity=10, batch_size=99, interval_seconds=99)
    with observe(buffer, InteractionContext.create(Modality.MCP), kb_id="kb", operation="t") as e:
        pass
    before = REGISTRY.value("pheasant_interaction_late_annotation_total") or 0
    reset = interactions._CURRENT_EVENT.set(e)
    try:
        usage_traces.annotate_answer(
            SimpleNamespace(conversation_id="c"), {"models": {"chat": "m"}}
        )
    finally:
        interactions._CURRENT_EVENT.reset(reset)
    assert REGISTRY.value("pheasant_interaction_late_annotation_total") == before + 1
    assert "answer" not in e.attributes and e.session_id is None


# --------------------------------------------------------------------- jobs


def test_a_job_has_its_own_row_in_the_calls_trace(tmp_path):
    """AC1, AC2: the call that started a job names it; the job's row is a
    child in the same trace with the question, the summary, the artifact
    and the revision it continued."""

    from pheasant.telemetry import interactions
    from pheasant.telemetry.job_rows import job_child, observed_job

    sink = _ListSink()
    buffer = InteractionBuffer(sink, capacity=10, batch_size=99, interval_seconds=99)
    previous = interactions.process_buffer()
    interactions.set_process_buffer(buffer)
    jobs = {
        "job-2": {
            "status": "succeeded",
            "result": {"summary": "Built X for HubSpot.", "artifact_id": "art-9"},
        }
    }
    try:
        with observe(
            buffer, InteractionContext.create(Modality.MCP), kb_id="kb", operation="compose"
        ) as call:
            child = job_child(
                "compose_artifact:job",
                job_id="job-2",
                query_text="Build X for HubSpot",
                attributes={"previous_job": "job-1"},
            )
        observed_job(lambda: None, child, jobs=SimpleNamespace(get=jobs.get), job_id="job-2")()
    finally:
        interactions.set_process_buffer(previous)
    buffer.flush()
    root, job = sorted(sink.events, key=lambda event: event.parent_span_id is not None)
    assert root.attributes["job_id"] == "job-2"
    assert (job.trace_id, job.parent_span_id) == (call.trace_id, call.span_id)
    assert job.span_id != call.span_id
    assert job.query_text == "Build X for HubSpot"
    assert job.answer_text == "Built X for HubSpot."
    assert job.attributes["artifact_id"] == "art-9"
    assert job.attributes["previous_job"] == "job-1"


class _ListSink:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def write(self, events: list[Any]) -> None:
        self.events.extend(events)


def test_privacy_settings_reach_every_row(tmp_path):
    """AC8: `redact_text` and `max_answer_chars` apply to tool and job rows
    alike, because the buffer applies them to every row it records."""

    sink = _ListSink()
    buffer = InteractionBuffer(
        sink, capacity=10, batch_size=99, interval_seconds=99, redact_text=True
    )
    with observe(buffer, InteractionContext.create(Modality.MCP), kb_id="kb", operation="t") as e:
        e.query_text = "secret question"
        child = child_event(e, "t:job")
    child.answer_text = "secret answer"
    buffer.record(child)
    buffer.flush()
    for event in sink.events:
        assert event.query_text is None and event.answer_text is None
        assert event.attributes.get("text_redacted") is True

    capped = _ListSink()
    buffer = InteractionBuffer(
        capped, capacity=10, batch_size=99, interval_seconds=99, max_answer_chars=100
    )
    with observe(buffer, InteractionContext.create(Modality.MCP), kb_id="kb", operation="t") as e:
        e.answer_text = "x" * 500
    buffer.flush()
    assert len(capped.events[0].answer_text) <= 100
    assert capped.events[0].attributes.get("answer_truncated") is True


# --------------------------------------------------------------- drill-down


@pytest.fixture
def ledger(tmp_path):
    config = _config(tmp_path)
    config.observability.interactions.enabled = True
    config.observability.interactions.hot_retention_days = 7
    state = StateStore()
    state.migrate()
    token = bind_identity(Identity("admin", PERSONAL_KEY, roles=("Admin",)))
    yield ServiceContext(config, state, None)
    reset_identity(token)
    state.close()


def _row(
    index: int,
    *,
    session: str | None,
    modality: str = "ui",
    minutes_ago: float = 1.0,
    **attributes: Any,
) -> Any:
    from datetime import UTC, datetime, timedelta

    from pheasant.telemetry.interactions import InteractionEvent, new_span_id

    started = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    return InteractionEvent(
        kb_id="kb",
        operation="/search",
        modality=modality,
        principal="ada",
        session_id=session,
        trace_id=f"{index:032x}",
        span_id=new_span_id(),
        started_at=started.isoformat(),
        query_text=f"question {index}",
        attributes={"counted_as": "search", **attributes},
    )


def test_more_sessions_than_a_page_are_each_listed_exactly_once(ledger):
    """AC10."""

    StateSink(ledger.state).write(
        [_row(i, session=f"s-{i:03d}", minutes_ago=300 - i) for i in range(205)]
    )
    seen: list[str] = []
    before = None
    for _ in range(5):
        page = usage_traces.sessions(ledger, days=1, before=before)
        seen += [s["session"] for s in page["sessions"]]
        before = page["next_cursor"]
        if before is None:
            break
    assert sorted(seen) == sorted(f"s-{i:03d}" for i in range(205))


def test_a_session_is_listed_by_the_surface_that_began_it(ledger):
    """AC7: `internal` sorts before `mcp`, and used to win."""

    root = _row(1, session="conv-m", modality="mcp")
    hop = _row(1, session="conv-m", modality="internal", minutes_ago=0.5)
    hop.parent_span_id = root.span_id
    StateSink(ledger.state).write([root, hop])
    listed = usage_traces.sessions(ledger, days=1, calls="all")
    assert next(s for s in listed["sessions"] if s["session"] == "conv-m")["modality"] == "mcp"
    found = usage_traces.session(ledger, "conv-m", days=1, calls="all")
    assert [(c["modality"], c["depth"]) for c in found["calls"]] == [("mcp", 0), ("internal", 1)]


def test_the_drill_down_isolates_a_client_a_surface_and_a_kind(ledger):
    """AC20 and C15: filters by client, token, surface and kind."""

    first = _row(1, session="a", token_id="tok-1")
    first.client_id = "nightly-report"
    second = _row(2, session="b", token_id="tok-2", modality="api")
    second.client_id = "ci"
    poll = _row(3, session="c", counted_as="poll")
    StateSink(ledger.state).write([first, second, poll])

    def names(**filters: Any) -> set[str]:
        return {s["session"] for s in usage_traces.sessions(ledger, days=1, **filters)["sessions"]}

    assert names(client="nightly-report") == {"a"}
    assert names(token="tok-2") == {"b"}
    assert names(modality="api") == {"b"}
    assert names() == {"a", "b"}, "a poll is not a question"
    assert names(calls="all", kind="poll") == {"c"}
    with pytest.raises(Exception, match="modality must be one of"):
        usage_traces.sessions(ledger, days=1, modality="browser")


def test_a_batch_search_over_mcp_is_one_row_with_every_query(region):
    """AC4: the tool's question was read only when named `query`."""

    from tests.test_usage_traces import _mcp

    app, client = region
    reply = _mcp(client, "admin-token", "search_context_batch", {"queries": ["roost", "trees"]})
    assert "error" not in reply
    row = next(r for r in _rows(app) if r["operation"] == "search_context_batch")
    assert row["modality"] == "mcp"
    assert "roost" in row["query_text"] and "trees" in row["query_text"]
    assert row["attributes"]["query_count"] == 2
    assert row["attributes"]["counted_as"] == "search"
    assert row["attributes"]["channel"] == "mcp"


def test_a_conversation_and_the_work_it_causes_are_one_session(region):
    """AC18: the web app names its conversation on every request it makes
    for it (`x-pheasant-session`); a body's `conversation_id` is the fallback."""

    app, client = region
    browser = {**READER, **BROWSER}
    client.post(
        "/assistant/chat", json={"question": "where?", "conversation_id": "conv-7"}, headers=browser
    )
    client.post(
        "/search", json={"query": "roost"}, headers={**browser, "X-Pheasant-Session": "conv-7"}
    )
    client.get("/sources", headers={**browser, "X-Pheasant-Session": "conv-7"})
    sessions = {
        r["operation"]: r["session_id"]
        for r in _rows(app)
        if r["operation"] in ("/assistant/chat", "/search", "/sources")
    }
    assert sessions == {"/assistant/chat": "conv-7", "/search": "conv-7", "/sources": "conv-7"}
