"""Activity: one record per action, from requested to claimed to done.

`services/activity.py` is a read model over the job registry and the index
queue. These tests hold its lifecycle (each queue state and job phase lands
on one named state), that an action keeps one id from waiting to done, that a
publication-only job folds into its task, that the item says which surface
started the work, and that HTTP, the event stream and MCP serve the same
items.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.jobs import JobRegistry
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import activity
from pheasant.services.errors import InvalidRequest, UnknownKnowledgeBase
from pheasant.sync.queue import IndexTask, queue_from_config
from tests.conftest import make_nats_queue_settings


def _task(task_id: str, source: str, state: str, **extra: Any) -> dict[str, Any]:
    return {
        "task_id": task_id,
        "request_id": f"req-{task_id}",
        "source": source,
        "mode": "incremental",
        "state": state,
        "enqueued_at": "2026-12-11T10:00:00+00:00",
        "visible_at": None,
        "waiting_seconds": 12.0,
        "claimed_by": "indexer-2" if state == "claimed" else None,
        "attempts": 1,
        "max_attempts": 3,
        "last_error": None,
        "position": None,
        **extra,
    }


def _job(job_id: str, *, active: bool = True, **extra: Any) -> dict[str, Any]:
    return {
        "id": job_id,
        "kind": "sync",
        "label": f"Indexing {job_id}",
        "targets": ["docs"],
        "status": "running" if active else "succeeded",
        "active": active,
        "stalled": False,
        "progress": {"phase": "embedding", "current": 4, "total": 10, "fraction": 0.4},
        "sources": [],
        "started_at": "2026-12-11T10:00:05+00:00",
        "finished_at": None if active else "2026-12-11T10:01:00+00:00",
        "error": None,
        "origin": None,
        **extra,
    }


def _queue(*tasks: dict[str, Any]) -> dict[str, Any]:
    return {"enabled": True, "listing": "ledger", "tasks": list(tasks), "depth": None}


# ---------------------------------------------------------------------------
# The lifecycle, named once
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("queue_state", "state", "flags"),
    [
        ("awaiting_claim", "waiting", {"retry": False, "lapsed": False}),
        ("retry_scheduled", "waiting", {"retry": True, "lapsed": False}),
        ("claim_lapsed", "waiting", {"retry": False, "lapsed": True}),
        ("claimed", "claimed", {"retry": False, "lapsed": False}),
    ],
)
def test_each_queue_state_is_one_lifecycle_state(
    queue_state: str, state: str, flags: dict[str, bool]
) -> None:
    [item] = activity.compose([], _queue(_task("t1", "docs", queue_state, position=1)))

    assert item["state"] == state
    assert item["active"] is True
    assert item["outcome"] is None
    assert {key: item[key] for key in flags} == flags
    assert item["id"] == item["task_id"] == "t1"
    assert item["source"] == "docs"


def test_a_dead_task_is_done_with_its_outcome() -> None:
    [item] = activity.compose([], _queue(_task("t1", "docs", "dead", last_error="boom")))

    assert (item["state"], item["outcome"], item["active"]) == ("done", "dead", False)
    assert item["error"] == "boom"


def test_a_job_before_its_first_progress_is_claimed_then_running_then_done() -> None:
    claimed = _job("j1", progress={"phase": "claimed", "current": 0, "total": None})
    running = _job("j1")
    stalled = _job("j1", stalled=True)
    failed = _job("j1", active=False, status="failed", error="disk full")

    states = [activity.compose([record], _queue())[0] for record in (claimed, running, stalled)]
    done = activity.compose([failed], _queue())[0]

    assert [item["state"] for item in states] == ["claimed", "running", "stalled"]
    assert (done["state"], done["outcome"], done["error"]) == ("done", "failed", "disk full")
    assert set(activity.STATES) >= {item["state"] for item in [*states, done]}


def test_job_activity_keeps_ledger_receipt_after_the_queue_row_is_gone() -> None:
    [item] = activity.compose(
        [_job("task-id", active=False, request_id="ledger-receipt")], _queue()
    )

    assert item["id"] == "task-id"
    assert item["request_id"] == "ledger-receipt"


def test_a_finished_export_carries_its_files_and_a_multi_source_job_its_rows() -> None:
    export = _job(
        "x1",
        active=False,
        kind="export",
        result={"files": [{"part": 1, "filename": "docs.zip", "bytes": 10, "documents": 2}]},
    )
    rows = [
        {
            "source": name,
            "phase": "embedding",
            "status": "running",
            "current": 1,
            "total": 2,
            "fraction": 0.5,
            "active": True,
            "stalled": False,
            "eta_seconds": 3,
        }
        for name in ("a", "b")
    ]
    many = _job("j2", sources=rows)
    single = _job("j3", sources=rows[:1])

    by_id = {item["id"]: item for item in activity.compose([export, many, single], _queue())}

    assert by_id["x1"]["files"] == [
        {"part": 1, "filename": "docs.zip", "bytes": 10, "documents": 2}
    ]
    assert [row["source"] for row in by_id["j2"]["sources"]] == ["a", "b"]
    assert "eta_seconds" not in by_id["j2"]["sources"][0]
    assert by_id["j3"]["sources"] == []
    assert by_id["j2"]["files"] == []


def test_an_action_keeps_one_id_from_waiting_to_done() -> None:
    """The indexer creates the claimed task's job with the task's id."""

    waiting = activity.compose([], _queue(_task("abc", "docs", "awaiting_claim")))[0]
    claimed = activity.compose(
        [_job("abc", progress={"phase": "claimed", "current": 0})],
        _queue(_task("abc", "docs", "claimed")),
    )
    done = activity.compose([_job("abc", active=False)], _queue())[0]

    assert len(claimed) == 1, "the task and its job are one item, not two"
    assert waiting["id"] == claimed[0]["id"] == done["id"] == "abc"
    assert claimed[0]["claimed_by"] == "indexer-2"
    assert claimed[0]["task_id"] == "abc" and claimed[0]["job_id"] == "abc"


def test_a_publication_folds_into_its_task_and_lends_its_origin() -> None:
    publication = _job(
        "pub1",
        active=False,
        origin="mcp",
        result={"status": "queued", "task_id": "t9"},
    )

    items = activity.compose([publication], _queue(_task("t9", "docs", "awaiting_claim")))

    assert [item["id"] for item in items] == ["t9"]
    assert items[0]["origin"] == "mcp"
    assert items[0]["state"] == "waiting"


def test_a_publication_whose_task_was_claimed_lends_the_job_its_origin() -> None:
    publication = _job(
        "pub1", active=False, origin="ui", result={"status": "queued", "task_id": "t9"}
    )

    items = activity.compose([publication, _job("t9")], _queue())

    assert [item["id"] for item in items] == ["t9"]
    assert items[0]["origin"] == "ui"


def test_active_items_come_first_newest_first() -> None:
    old = _job("old", started_at="2026-12-11T09:00:00+00:00")
    new = _job("new", started_at="2026-12-11T11:00:00+00:00")
    finished = _job("fin", active=False, finished_at="2026-12-11T12:00:00+00:00")

    ids = [item["id"] for item in activity.compose([finished, old, new], _queue())]

    assert ids == ["new", "old", "fin"]


def test_the_version_ignores_clocks_and_follows_everything_else() -> None:
    a = activity.compose([], _queue(_task("t1", "docs", "awaiting_claim", waiting_seconds=1.0)))
    b = activity.compose([], _queue(_task("t1", "docs", "awaiting_claim", waiting_seconds=9.0)))
    c = activity.compose([], _queue(_task("t1", "docs", "claimed")))

    assert activity.version(a) == activity.version(b)
    assert activity.version(a) != activity.version(c)


# ---------------------------------------------------------------------------
# Where the work came from
# ---------------------------------------------------------------------------


def test_a_job_records_the_surface_that_started_it(tmp_path: Path) -> None:
    from pheasant.telemetry.interactions import InteractionContext, Modality, observe

    registry = JobRegistry()
    with observe(None, InteractionContext.create(Modality.MCP), kb_id="kb", operation="t"):
        started_by_agent = registry.create("sync", "Indexing docs", ["docs"])
    unobserved = registry.create("sync", "Indexing docs", ["other"])
    explicit = registry.create("sync", "Indexing docs", ["third"], origin="cli")

    assert started_by_agent.as_dict()["origin"] == "mcp"
    assert unobserved.as_dict()["origin"] is None
    assert explicit.as_dict()["origin"] == "cli"


# ---------------------------------------------------------------------------
# Every surface serves the same items
# ---------------------------------------------------------------------------


def _config(tmp_path: Path, *, queue: bool) -> PheasantConfig:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "a.md").write_text("# A\n\nThe gateway rotates nightly.\n", encoding="utf-8")
    payload: dict[str, Any] = {
        "pheasant": {
            "name": "activity",
            "state_path": str(tmp_path / "state"),
            "workspace_root": str(workspace),
            "exports_path": str(tmp_path / "exports"),
        },
        "storage": {"graph_snapshots": False},
        "sources": [{"name": "docs", "type": "markdown_folder", "path": str(workspace)}],
    }
    if queue:
        payload["sync"] = {"queue": make_nats_queue_settings()}
    return PheasantConfig.model_validate(payload)


@pytest.fixture
def queued(tmp_path: Path) -> PheasantTools:
    tools = PheasantTools(_config(tmp_path, queue=True))
    queue = queue_from_config(tools.config, tools.state)
    try:
        for name in ("one", "two"):
            queue.publish(IndexTask(id=f"idx-{name}", source_id=name, max_attempts=1))
    finally:
        queue.close()
    return tools


def _stable(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        **payload,
        "items": [
            {**item, "waiting_seconds": None}
            for item in payload["items"]
            if item["task_id"]  # each process's own registry differs; the queue is shared
        ],
    }


def test_a_published_sync_is_visible_before_any_indexer_claims_it(queued: PheasantTools) -> None:
    kb = queued.config.knowledge_base_id

    listing = queued.list_activity(kb)

    waiting = [item for item in listing["items"] if item["state"] == "waiting"]
    assert [item["source"] for item in waiting] == ["two", "one"] or [
        item["source"] for item in waiting
    ] == ["one", "two"]
    assert listing["counts"]["waiting"] == 2
    assert listing["active_count"] == 2
    assert listing["queue"]["enabled"] is True
    assert listing["states"] == list(activity.STATES)
    assert {item["position"] for item in waiting} == {1, 2}


def test_both_surfaces_list_the_same_activity(queued: PheasantTools, tmp_path: Path) -> None:
    client = TestClient(create_app(queued.config, config_path=str(tmp_path / "pheasant.yaml")))
    kb = queued.config.knowledge_base_id

    over_http = client.get("/activity", params={"knowledge_base": kb})
    over_mcp = queued.list_activity(kb)

    assert over_http.status_code == 200, over_http.text
    stable_http, stable_mcp = _stable(over_http.json()), _stable(over_mcp)
    assert stable_http["items"] == stable_mcp["items"]
    assert stable_http["queue"] == stable_mcp["queue"]


def test_request_id_is_an_exact_activity_lookup_on_http_and_mcp(
    queued: PheasantTools, tmp_path: Path
) -> None:
    client = TestClient(create_app(queued.config, config_path=str(tmp_path / "pheasant.yaml")))
    kb = queued.config.knowledge_base_id
    listing = queued.list_activity(kb)
    receipt = listing["items"][0]["request_id"]

    over_http = client.get("/activity", params={"knowledge_base": kb, "request_id": receipt})
    over_mcp = queued.list_activity(kb, request_id=receipt)

    assert over_http.status_code == 200, over_http.text
    assert [item["request_id"] for item in over_http.json()["items"]] == [receipt]
    assert [item["request_id"] for item in over_mcp["items"]] == [receipt]


def test_both_surfaces_refuse_alike(queued: PheasantTools, tmp_path: Path) -> None:
    client = TestClient(create_app(queued.config, config_path=str(tmp_path / "pheasant.yaml")))

    unknown = client.get("/activity", params={"knowledge_base": "elsewhere"})
    with pytest.raises(UnknownKnowledgeBase) as refused:
        queued.list_activity("elsewhere")
    assert unknown.status_code == 404
    assert unknown.json()["detail"] == str(refused.value)

    bad = client.get("/activity", params={"limit": 0})
    with pytest.raises(InvalidRequest) as invalid:
        queued.list_activity(queued.config.knowledge_base_id, 0)
    assert bad.status_code == invalid.value.status == 422
    assert bad.json()["detail"] == str(invalid.value)


def test_a_region_without_a_queue_still_lists_its_jobs(tmp_path: Path) -> None:
    tools = PheasantTools(_config(tmp_path, queue=False))
    job = tools.jobs.create("export", "Exporting docs (zip)", ["export:abc"])

    listing = tools.list_activity(tools.config.knowledge_base_id)

    assert listing["queue"]["enabled"] is False
    assert [item["id"] for item in listing["items"]] == [job.id]
    assert listing["items"][0]["state"] in {"claimed", "running"}


def _events(response: Any, *, until: str) -> list[str]:
    seen: list[str] = []
    block: list[str] = []
    for line in response.iter_lines():
        if line:
            block.append(line)
            continue
        if block:
            seen.append("\n".join(block))
            if any(until in entry for entry in block):
                return seen
            block = []
    return seen


def test_the_stream_sends_the_snapshot_and_resumes_without_repeating_it(
    queued: PheasantTools, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.api import activity_routes

    monkeypatch.setattr(activity_routes, "PING_SECONDS", 0.5)
    monkeypatch.setattr(activity_routes, "MAX_STREAM_SECONDS", 2.0)
    client = TestClient(create_app(queued.config, config_path=str(tmp_path / "pheasant.yaml")))

    with client.stream("GET", "/activity/stream") as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        events = _events(response, until="event: snapshot")
    assert events[0] == "retry: 3000"
    snapshot = events[-1]
    event_id = next(line[4:] for line in snapshot.splitlines() if line.startswith("id: "))
    data = json.loads(next(line[6:] for line in snapshot.splitlines() if line.startswith("data: ")))
    assert data["version"] == event_id
    assert data["counts"]["waiting"] == 2

    with client.stream("GET", "/activity/stream", headers={"Last-Event-ID": event_id}) as again:
        resumed = _events(again, until=": ping")
    assert not any("event: snapshot" in entry for entry in resumed), resumed


def test_the_stream_ends_by_itself_so_the_browser_reconnects(
    queued: PheasantTools, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.api import activity_routes

    monkeypatch.setattr(activity_routes, "MAX_STREAM_SECONDS", 1.0)
    client = TestClient(create_app(queued.config, config_path=str(tmp_path / "pheasant.yaml")))
    with client.stream("GET", "/activity/stream") as response:
        events = _events(response, until="never sent")
    assert events[0] == "retry: 3000"
    assert sum("event: snapshot" in entry for entry in events) == 1
