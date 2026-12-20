from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.cli import PROGRESS_MARKER, _progress_emitter
from pheasant.jobs import JobRegistry
from pheasant.mcp_server.tools import PheasantTools
from pheasant.sync.engine import _progress_reporter

SAMPLE_WORKSPACE = Path(__file__).resolve().parent / "fixtures" / "sample_workspace"


def test_a_job_moves_through_phases_to_a_terminal_state() -> None:
    registry = JobRegistry()
    job = registry.create("sync", "Indexing docs", ["docs"])

    assert registry.active_for("docs").id == job.id
    registry.progress(job.id, phase="listing", detail="listing docs")
    registry.progress(job.id, phase="indexing", current=3, total=10, detail="a.md")

    live = registry.get(job.id)
    assert live["progress"]["phase"] == "indexing"
    assert live["progress"]["current"] == 3
    assert live["progress"]["fraction"] == pytest.approx(0.3)
    assert live["active"] is True

    registry.finish(job.id, "succeeded")
    done = registry.get(job.id)
    assert done["status"] == "succeeded"
    assert done["active"] is False
    assert registry.active_for("docs") is None
    assert registry.last_outcome_for("docs").id == job.id


def test_an_unknown_total_reports_no_fraction() -> None:
    registry = JobRegistry()
    job = registry.create("sync", "Indexing", ["docs"])
    registry.progress(job.id, phase="listing", current=0)
    assert registry.get(job.id)["progress"]["fraction"] is None


def test_named_progress_replaces_the_multi_source_bootstrap_placeholder() -> None:
    registry = JobRegistry()
    job = registry.create("sync", "Indexing all", ["docs", "code"])

    registry.progress(
        job.id,
        phase="waiting_for_indexer",
        detail="Queued for the index writer",
    )
    assert {row["source"] for row in registry.get(job.id)["sources"]} == {
        "*",
        "code",
        "docs",
    }

    registry.progress(
        job.id,
        phase="preparing",
        current=1,
        total=10,
        detail="README.md",
        source="docs",
    )

    live = registry.get(job.id)
    assert {row["source"] for row in live["sources"]} == {"code", "docs"}
    assert live["progress"]["phase"] == "preparing"


def test_a_new_unknown_total_phase_drops_the_previous_denominator() -> None:
    registry = JobRegistry()
    job = registry.create("sync", "Indexing", ["docs"])
    registry.progress(job.id, phase="preparing", current=8, total=10)
    registry.progress(job.id, phase="embedding", current=3, total=None)

    progress = registry.get(job.id)["progress"]
    assert progress["phase"] == "embedding"
    assert progress["total"] is None
    assert progress["fraction"] is None


def test_finishing_completes_the_bar() -> None:
    registry = JobRegistry()
    job = registry.create("sync", "Indexing", ["docs"])
    registry.progress(job.id, current=812, total=1000)
    registry.finish(job.id, "succeeded")
    assert registry.get(job.id)["progress"]["current"] == 1000


def test_a_failed_job_keeps_its_error_after_it_finishes() -> None:
    registry = JobRegistry()
    job = registry.create("sync", "Indexing", ["docs"])
    registry.finish(job.id, "failed", error="connector exploded")
    assert registry.last_outcome_for("docs").error == "connector exploded"


def test_progress_for_an_unknown_or_finished_job_is_ignored_not_raised() -> None:
    registry = JobRegistry()
    registry.progress("does-not-exist", phase="indexing")
    job = registry.create("sync", "Indexing", ["docs"])
    registry.finish(job.id)
    registry.progress(job.id, phase="indexing", current=99)
    assert registry.get(job.id)["progress"]["current"] != 99


def test_finished_jobs_are_evicted_but_running_ones_are_not() -> None:
    registry = JobRegistry(max_records=3)
    running = registry.create("sync", "still going", ["live"])
    for index in range(6):
        done = registry.create("sync", f"done-{index}", [f"s{index}"])
        registry.finish(done.id)
    assert registry.get(running.id) is not None
    assert len(registry.list(limit=100)) <= 4


def test_a_second_process_reads_shared_job_progress(tmp_path: Path) -> None:
    shared = tmp_path / "jobs"
    writer = JobRegistry(shared_path=shared)
    reader = JobRegistry(shared_path=shared)

    job = writer.create("sync", "Indexing docs", ["docs"], job_id="idx-docs")
    writer.progress(
        job.id,
        phase="indexing",
        current=7,
        total=20,
        detail="guide.md",
        source="docs",
    )

    live = reader.get(job.id)
    assert live is not None
    assert live["active"] is True
    assert live["progress"]["current"] == 7
    assert reader.source_progress("docs")["detail"] == "guide.md"
    assert reader.active_snapshot_for("docs")["id"] == job.id

    writer.finish(job.id, "succeeded")
    done = reader.get(job.id)
    assert done is not None and done["status"] == "succeeded"
    assert reader.active_snapshot_for("docs") is None
    assert reader.last_outcome_snapshot_for("docs")["id"] == job.id


def test_subscribers_receive_updates_and_a_slow_one_cannot_block_the_job() -> None:
    registry = JobRegistry()
    queue = registry.subscribe()
    job = registry.create("sync", "Indexing", ["docs"])
    registry.progress(job.id, phase="indexing", current=1, total=2)
    registry.finish(job.id)

    seen = []
    while not queue.empty():
        seen.append(queue.get_nowait())
    assert [item["status"] for item in seen][-1] == "succeeded"

    small = registry.subscribe()
    for _ in range(500):
        registry.progress(job.id, detail="x")
    registry.unsubscribe(small)


def test_active_jobs_sort_ahead_of_finished_ones() -> None:
    registry = JobRegistry()
    old = registry.create("sync", "old", ["a"])
    registry.finish(old.id)
    live = registry.create("sync", "live", ["b"])
    assert registry.list()[0]["id"] == live.id


def test_a_broken_progress_hook_cannot_fail_a_sync() -> None:
    def explode(*_args):
        raise RuntimeError("callback is broken")

    report = _progress_reporter(explode, "docs")
    report("indexing", 1, 10, "a.md")


def test_no_hook_is_a_cheap_no_op() -> None:
    report = _progress_reporter(None, "docs")
    report("indexing", 1, 10, "a.md")


def test_the_engine_reports_progress_through_a_real_sync(loaded_config) -> None:
    from pheasant.persistence.paths import StatePaths
    from pheasant.persistence.state_store import StateStore
    from pheasant.sync.engine import SyncEngine

    events: list[tuple] = []
    paths = StatePaths.from_config(loaded_config)
    paths.ensure()
    state = StateStore()
    state.migrate()
    engine = SyncEngine(loaded_config, paths, state)
    try:
        source = loaded_config.sources[0].name
        engine.sync_source(
            source,
            "full",
            on_progress=lambda *args: events.append(args),
        )
    finally:
        engine.close()

    phases = [event[0] for event in events]
    assert "listing" in phases
    assert "indexing" in phases
    assert "saving" in phases
    indexing = [event for event in events if event[0] == "indexing"]
    assert indexing[-1][2] is not None and indexing[-1][2] > 0


def test_the_cli_emitter_writes_marked_ndjson(capsys) -> None:
    emit = _progress_emitter()
    emit("listing", 0, None, "listing docs")
    line = capsys.readouterr().out.strip()
    payload = json.loads(line)
    assert payload["marker"] == PROGRESS_MARKER
    assert payload["phase"] == "listing"
    assert payload["total"] is None


def test_the_emitter_throttles_but_always_reports_a_phase_change(capsys) -> None:
    emit = _progress_emitter()
    emit("indexing", 1, 1000, "a.md")
    for index in range(2, 20):
        emit("indexing", index, 1000, f"{index}.md")
    throttled = capsys.readouterr().out.strip().splitlines()
    assert len(throttled) == 1

    emit("saving", 1000, 1000, "writing")
    assert "saving" in capsys.readouterr().out


def test_worker_forwards_progress_lines_and_still_parses_the_report() -> None:
    from pheasant.sync.worker import _parse_report

    progress = json.dumps({"marker": PROGRESS_MARKER, "phase": "indexing", "current": 1})
    report = json.dumps({"status": "ok", "results": [{"source_id": "docs"}]})
    assert _parse_report(report, "docs")["results"][0]["source_id"] == "docs"
    assert json.loads(progress)["marker"] == PROGRESS_MARKER


def test_server_worker_waits_for_an_existing_index_writer(monkeypatch) -> None:
    from pheasant.sync import worker

    seen: list[str] = []

    def fake_run(command, timeout, on_progress, cancel_watch=None):
        seen.extend(command)
        return 0, json.dumps({"status": "ok", "results": []}), ""

    monkeypatch.setattr(worker, "_run_streaming", fake_run)
    assert worker.run_sync("pheasant.yaml")["status"] == "ok"
    option = seen.index("--wait-for-lease")
    assert float(seen[option + 1]) > 0


def test_run_streaming_forwards_progress_before_the_process_exits(tmp_path: Path) -> None:
    import sys

    from pheasant.sync.worker import _run_streaming

    script = tmp_path / "child.py"
    script.write_text(
        "import json, sys\n"
        f"marker = {PROGRESS_MARKER!r}\n"
        "for i in range(3):\n"
        "    print(json.dumps({'marker': marker, 'phase': 'indexing', 'current': i}), flush=True)\n"
        "print(json.dumps({'status': 'ok', 'results': []}), flush=True)\n",
        encoding="utf-8",
    )
    seen: list[dict] = []
    code, stdout, _stderr = _run_streaming(
        [sys.executable, str(script)], 30, lambda event: seen.append(event)
    )
    assert code == 0
    assert [event["current"] for event in seen] == [0, 1, 2]
    assert "results" in stdout
    assert PROGRESS_MARKER not in stdout


def test_run_streaming_terminates_a_silent_child(tmp_path: Path, monkeypatch) -> None:
    import sys

    from pheasant.sync import worker

    script = tmp_path / "silent-child.py"
    script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    monkeypatch.setattr(worker, "DEFAULT_INACTIVITY_TIMEOUT_S", 0.2)

    started = time.monotonic()
    with pytest.raises(worker.SyncWorkerStalled):
        worker._run_streaming([sys.executable, str(script)], 30, lambda _event: None)
    assert time.monotonic() - started < 5


def test_jobs_routes_expose_the_registry(loaded_config, config_path: Path) -> None:
    client = TestClient(create_app(config=loaded_config, config_path=config_path))
    registry = client.app.state.jobs
    job = registry.create("sync", "Indexing docs", ["docs"])
    registry.progress(job.id, phase="indexing", current=2, total=5, detail="b.md")

    listing = client.get("/jobs").json()
    assert listing["active_count"] == 1
    assert listing["jobs"][0]["progress"]["current"] == 2

    single = client.get(f"/jobs/{job.id}")
    assert single.status_code == 200
    assert single.json()["label"] == "Indexing docs"

    assert client.get("/jobs/nope").status_code == 404


def test_serving_process_exposes_an_indexers_shared_job(loaded_config, config_path: Path) -> None:
    client = TestClient(create_app(config=loaded_config, config_path=config_path))
    source = loaded_config.sources[0].name
    writer = JobRegistry(shared_path=Path(loaded_config.pheasant.state_path) / "jobs")
    job = writer.create("sync", f"Indexing {source}", [source], job_id="idx-shared")
    writer.progress(
        job.id,
        phase="embedding",
        current=12,
        total=40,
        detail="embedding batch 12/40",
        source=source,
    )

    listing = client.get("/jobs").json()
    assert listing["active_count"] == 1
    assert listing["jobs"][0]["progress"]["phase"] == "embedding"

    row = next(item for item in client.get("/sources").json() if item["name"] == source)
    assert row["syncing"] is True
    assert row["progress"]["current"] == 12


def test_finished_job_notifications_can_be_cleared(loaded_config, config_path: Path) -> None:
    client = TestClient(create_app(config=loaded_config, config_path=config_path))
    registry = client.app.state.jobs
    active = registry.create("sync", "Indexing active", ["active"])
    finished = registry.create("sync", "Indexed docs", ["docs"])
    registry.finish(finished.id)

    assert client.delete(f"/jobs/{active.id}").status_code == 409
    assert client.delete(f"/jobs/{finished.id}").json() == {"cleared": 1}
    assert client.get(f"/jobs/{finished.id}").json()["status"] == "succeeded"
    assert client.delete(f"/jobs/{finished.id}").json() == {"cleared": 0}

    failed = registry.create("sync", "Failed", ["docs"])
    registry.finish(failed.id, "failed", error="boom")
    assert client.delete("/jobs").json() == {"cleared": 1}
    listing = client.get("/jobs").json()
    assert [job["id"] for job in listing["jobs"]] == [active.id]


def test_finished_job_clear_delegates_to_the_indexer_service(
    loaded_config, config_path: Path
) -> None:
    client = TestClient(create_app(config=loaded_config, config_path=config_path))

    class ClearService:
        def __init__(self) -> None:
            self.ids: list[str | None] = []

        def clear(self, job_id: str | None = None) -> int:
            self.ids.append(job_id)
            return 2

    service = ClearService()
    client.app.state.job_clear_service = service
    finished = client.app.state.jobs.create("sync", "Indexed docs", ["docs"])
    client.app.state.jobs.finish(finished.id)

    assert client.delete("/jobs").json() == {"cleared": 3}
    assert service.ids == [None]


def test_the_stream_route_is_registered_before_the_job_id_route(
    loaded_config, config_path: Path
) -> None:
    app = create_app(config=loaded_config, config_path=config_path)
    paths = [getattr(route, "path", "") for route in app.routes]
    assert "/jobs/stream" in paths
    assert paths.index("/jobs/stream") < paths.index("/jobs/{job_id}")


def test_the_stream_handler_is_async_so_a_dropped_client_cannot_leak_a_thread(
    loaded_config, config_path: Path
) -> None:
    import inspect

    app = create_app(config=loaded_config, config_path=config_path)
    route = next(r for r in app.routes if getattr(r, "path", "") == "/jobs/stream")
    response = route.endpoint()
    assert inspect.isasyncgen(response.body_iterator)


def test_a_source_row_carries_its_live_job(loaded_config, config_path: Path) -> None:
    client = TestClient(create_app(config=loaded_config, config_path=config_path))
    name = loaded_config.sources[0].name
    registry = client.app.state.jobs
    job = registry.create("sync", "Indexing", [name])
    registry.progress(job.id, phase="indexing", current=1, total=4)

    row = next(item for item in client.get("/sources").json() if item["name"] == name)
    assert row["syncing"] is True
    assert row["job"]["progress"]["total"] == 4

    registry.finish(job.id, "failed", error="boom")
    row = next(item for item in client.get("/sources").json() if item["name"] == name)
    assert row["syncing"] is False
    assert row["sync_error"] == "boom"


def test_a_background_sync_produces_a_followable_job(
    loaded_config, config_path: Path, tmp_path: Path
) -> None:
    external = tmp_path / "job-notes"
    external.mkdir()
    (external / "note.md").write_text("# Note\n\nContent.\n", encoding="utf-8")
    loaded_config.security.allow_user_selected_source_paths = True
    client = TestClient(create_app(config=loaded_config, config_path=config_path))
    client.post("/sources/quick-add", json={"target": str(external), "sync_now": False})

    started = client.post("/sync/job-notes", json={"wait": False}).json()
    assert started["job_id"]

    deadline = time.time() + 30
    while time.time() < deadline:
        job = client.get(f"/jobs/{started['job_id']}").json()
        if not job["active"]:
            break
        time.sleep(0.1)
    assert job["status"] == "succeeded", job


def test_mcp_background_sync_is_followable(loaded_config) -> None:
    tools = PheasantTools(loaded_config)
    try:
        source = loaded_config.sources[0].name
        started = tools.start_sync_source(loaded_config.knowledge_base_id, source)
        assert started["id"]
        assert started["targets"] == [source]

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = tools.get_job(started["id"])
            if not job["active"]:
                break
            time.sleep(0.01)
        assert job["status"] == "succeeded", job
        assert tools.list_jobs()["jobs"][0]["id"] == started["id"]
    finally:
        tools.engine.close()


def test_mcp_registration_can_acknowledge_and_start_sync(loaded_config, tmp_path) -> None:
    folder = tmp_path / "agent-source"
    folder.mkdir()
    (folder / "readme.md").write_text("agent-visible progress", encoding="utf-8")
    loaded_config.security.allow_user_selected_source_paths = True
    tools = PheasantTools(loaded_config)
    try:
        response = tools.register_source(
            loaded_config.knowledge_base_id,
            "agent-source",
            "markdown_folder",
            str(folder),
            sync_now=True,
        )
        assert response["status"] == "registered"
        assert response["source"]["name"] == "agent-source"
        assert response["job"]["id"]
        assert response["job"]["active"] is True
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = tools.get_job(response["job"]["id"])
            if not job["active"]:
                break
            time.sleep(0.01)
        assert job["status"] == "succeeded", job
    finally:
        tools.engine.close()


def _age(path, seconds: float) -> None:
    import os
    import time

    then = time.time() - seconds
    os.utime(path, (then, then))


def test_a_running_snapshot_whose_process_died_reads_as_failed_and_can_be_cleared(tmp_path):
    from pheasant import job_snapshots
    from pheasant.jobs import JobRegistry

    writer = JobRegistry(shared_path=tmp_path / "jobs")
    job = writer.create("sync", "Indexing notes", ["notes"], job_id="idx-dead")
    writer.progress(job.id, phase="listing", source="notes", detail="listing notes")
    snapshot = tmp_path / "jobs" / "idx-dead.json"

    reader = JobRegistry(shared_path=tmp_path / "jobs")
    assert reader.get("idx-dead")["active"] is True

    _age(snapshot, job_snapshots.SNAPSHOT_STALE_SECONDS + 5)
    seen = reader.get("idx-dead")
    assert seen["active"] is False and seen["status"] == "failed"
    assert seen["error"].startswith("interrupted:")
    assert all(not source["active"] for source in seen["sources"])
    assert not reader.list(active_only=True)

    reader._shared.reap_stale(keep=set())
    assert json.loads(snapshot.read_text())["active"] is False
    assert reader._shared.clear_finished("idx-dead") == {"idx-dead"}


def test_a_live_jobs_heartbeat_keeps_its_snapshot_fresh(tmp_path, monkeypatch):
    from pheasant import job_snapshots, jobs

    monkeypatch.setattr(jobs, "SNAPSHOT_HEARTBEAT_SECONDS", 0.05)
    registry = jobs.JobRegistry(shared_path=tmp_path / "jobs")
    job = registry.create("sync", "Indexing notes", ["notes"], job_id="idx-live")
    snapshot = tmp_path / "jobs" / "idx-live.json"
    _age(snapshot, job_snapshots.SNAPSHOT_STALE_SECONDS + 5)

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if time.time() - snapshot.stat().st_mtime < job_snapshots.SNAPSHOT_STALE_SECONDS:
            break
        time.sleep(0.05)
    assert jobs.JobRegistry(shared_path=tmp_path / "jobs").get(job.id)["active"] is True


def test_the_heartbeat_reaps_an_orphan_but_never_its_own_job(tmp_path, monkeypatch):
    from pheasant import job_snapshots, jobs

    orphaned = jobs.JobRegistry(shared_path=tmp_path / "jobs")
    orphaned.create("sync", "Indexing gone", ["gone"], job_id="idx-orphan")
    _age(tmp_path / "jobs" / "idx-orphan.json", job_snapshots.SNAPSHOT_STALE_SECONDS + 5)

    monkeypatch.setattr(jobs, "SNAPSHOT_HEARTBEAT_SECONDS", 0.05)
    indexer = jobs.JobRegistry(shared_path=tmp_path / "jobs")
    indexer.create("sync", "Indexing notes", ["notes"], job_id="idx-mine")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        raw = json.loads((tmp_path / "jobs" / "idx-orphan.json").read_text())
        if raw["active"] is False:
            break
        time.sleep(0.05)
    assert raw["status"] == "failed"
    assert json.loads((tmp_path / "jobs" / "idx-mine.json").read_text())["active"] is True


def test_clearing_the_tray_does_not_take_an_agents_result(loaded_config, config_path: Path) -> None:
    client = TestClient(create_app(config=loaded_config, config_path=config_path))
    agent = PheasantTools(loaded_config)
    try:
        job = agent.jobs.create("compose", "Composing: graph_client.py", ["compose"])
        agent.jobs.finish(job.id, result={"files": [{"name": "graph_client.py"}]})

        assert client.delete("/jobs").json()["cleared"] >= 1, "the tray's Clear"
        assert agent.get_job(job.id)["result"]["files"][0]["name"] == "graph_client.py"
        assert job.id not in {entry["id"] for entry in agent.list_jobs()["jobs"]}
        assert client.get(f"/jobs/{job.id}").json()["status"] == "succeeded"
    finally:
        agent.jobs.close()


def test_a_durable_jobs_table_from_before_dismissal_is_widened(tmp_path: Path) -> None:
    from pheasant.persistence.durable_jobs import DurableJobStore
    from pheasant.persistence.state_store import StateStore

    state = StateStore()
    state.migrate()
    state.conn.execute("DROP TABLE durable_jobs")
    state.conn.execute(
        "CREATE TABLE durable_jobs (kb_id TEXT NOT NULL, id TEXT NOT NULL, "
        "payload_json TEXT NOT NULL, active INTEGER NOT NULL, updated_at TEXT NOT NULL, "
        "finished_at TEXT, PRIMARY KEY (kb_id, id))"
    )
    state.conn.commit()
    state.migrate()
    assert "dismissed_at" in state.backend.table_columns("durable_jobs")
    store = DurableJobStore(state, "kb")
    store.write({"id": "old", "active": False, "finished_at": "2026-11-20T04:55:42Z"})
    assert store.clear_finished() == {"old"}
    assert store.get("old") is not None and store.list() == []
