from __future__ import annotations

import contextlib
import hashlib
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.persistence.state_store import StateStore
from pheasant.sync.lanes import (
    BULK,
    LIVE,
    LaneScheduler,
    lane_count,
    lanes_enabled,
    priority_of,
    publish_sources,
)
from pheasant.sync.queue import IndexTask, queue_from_config


def _task(source: str, task_id: str | None = None, **kwargs: Any) -> IndexTask:
    return IndexTask(
        id=task_id or f"t-{source}-{kwargs.get('mode', 'incremental')}", source_id=source, **kwargs
    )


class _FakeQueue:
    def __init__(self, tasks: list[IndexTask] | None = None) -> None:
        self.lock = threading.Lock()
        self.tasks = list(tasks or [])
        self.acked: list[str] = []
        self.nacked: list[str] = []

    def put(self, task: IndexTask) -> None:
        with self.lock:
            self.tasks.append(task)

    def claim(self, owner: str, *, visibility_seconds: float) -> IndexTask | None:
        with self.lock:
            if self.tasks:
                return self.tasks.pop(0)
        time.sleep(0.02)
        return None

    def ack(self, task: IndexTask) -> None:
        with self.lock:
            self.acked.append(str(task.id))

    def nack(self, task: IndexTask, error: str) -> None:
        with self.lock:
            self.nacked.append(str(task.id))


def _scheduler(
    queue: Any, handle: Any, *, lanes: int = 3, live_lanes: int = 1, kb_of: Any = None
) -> LaneScheduler:
    return LaneScheduler(
        queue,
        handle,
        owner="test",
        lanes=lanes,
        live_lanes=live_lanes,
        buffer=32,
        visibility_seconds=60,
        kb_of=kb_of or (lambda source: source.split("~", 1)[0] if "~" in source else "kb"),
        stop=threading.Event(),
        keepalive=lambda task: contextlib.nullcontext(),
    )


def test_link_recovery_yields_to_waiting_work_and_preserves_live_capacity() -> None:
    queue = _FakeQueue()
    lanes = _scheduler(queue, lambda task: None, lanes=2, live_lanes=1)
    release = threading.Event()
    try:
        assert lanes.offer_recovery(_task("owed"), lambda: release.wait(10))
        lanes.admit(_task("bulk", mode="full"))
        assert lanes.next() is None
        lanes.admit(_task("live"))
        assert lanes.next().source == "live"
    finally:
        release.set()
        lanes.join(10)
    assert not lanes.offer_recovery(_task("another"), lambda: None)
    assert not queue.acked and not queue.nacked


def test_independent_link_pass_uses_one_spare_bulk_slot() -> None:
    lanes = _scheduler(_FakeQueue(), lambda task: None, lanes=4, live_lanes=1)
    release = threading.Event()
    try:
        lanes.admit(_task("bulk", mode="full"))
        with lanes.cond:
            lanes._start(lanes.next(), lambda: release.wait(10))
        task = _task("owed", payload={"operation": "recover_links"})
        assert not lanes.offer_recovery(_task("bulk"), lambda: None, concurrent=True)
        assert lanes.offer_recovery(task, lambda: release.wait(10), concurrent=True)
        assert not lanes.offer_recovery(_task("another"), lambda: None, concurrent=True)
        lanes.admit(_task("foreground"))
        assert lanes.next().source == "foreground"
    finally:
        release.set()
        lanes.join(10)


def test_priority_is_read_off_the_task() -> None:
    assert priority_of(_task("a")) == LIVE
    assert priority_of(_task("a", mode="full")) == BULK
    assert priority_of(_task("a", mode="repair")) == BULK
    assert priority_of(_task("a", payload={"operation": "prune_documents"})) == LIVE
    assert priority_of(_task("a", payload={"priority": "bulk"})) == BULK
    assert priority_of(_task("a", mode="full", payload={"priority": "live"})) == LIVE


def test_one_lane_is_the_old_serial_drain() -> None:
    config = PheasantConfig.model_validate({"pheasant": {"defaults": "standalone"}})
    assert lane_count(config) == 1
    assert lanes_enabled(config) is False


def test_live_work_goes_first_and_always_has_a_lane() -> None:
    scheduler = _scheduler(_FakeQueue(), lambda task: None, lanes=3, live_lanes=1)
    for source in ("b1", "b2", "b3"):
        scheduler.admit(_task(source, mode="full"))
    first = scheduler.next()
    second = scheduler.next()
    assert {first.source, second.source} == {"b1", "b2"}
    scheduler.running = {first.source: first, second.source: second}
    assert scheduler.next() is None
    scheduler.admit(_task("edit"))
    chosen = scheduler.next()
    assert chosen.source == "edit" and chosen.priority == LIVE


def test_one_source_never_runs_in_two_lanes_and_keeps_its_order() -> None:
    scheduler = _scheduler(_FakeQueue(), lambda task: None, lanes=3)
    scheduler.admit(_task("a", "a-1"))
    scheduler.admit(_task("a", "a-2"))
    first = scheduler.next()
    assert first.task.id == "a-1"
    scheduler.running = {"a": first}
    assert scheduler.next() is None
    scheduler.running = {}
    assert scheduler.next().task.id == "a-2"


def test_knowledge_bases_take_turns() -> None:
    scheduler = _scheduler(_FakeQueue(), lambda task: None, lanes=8)
    for index in range(3):
        scheduler.admit(_task(f"big~s{index}"))
    scheduler.admit(_task("small~only"))
    order = []
    while (item := scheduler.next()) is not None:
        order.append(item.kb)
        scheduler.running[item.source] = item
    assert order[:2] in (["big", "small"], ["small", "big"])
    assert order.count("big") == 3


def test_the_claim_is_stamped_for_telemetry() -> None:
    scheduler = _scheduler(_FakeQueue(), lambda task: None)
    item = scheduler.admit(_task("a", payload={"_timing": {"enqueued_at": "2026-12-14T00:00:00Z"}}))
    timing = item.task.payload["_timing"]
    assert timing["enqueued_at"] == "2026-12-14T00:00:00Z"
    assert timing["claimed_at"] and timing["priority"] == LIVE


def test_tasks_are_acked_and_failures_nacked_without_stopping_other_lanes() -> None:
    queue = _FakeQueue([_task("ok", "ok-1"), _task("bad", "bad-1"), _task("ok", "ok-2")])

    def handle(task: IndexTask) -> None:
        if task.source_id == "bad":
            raise RuntimeError("boom")

    scheduler = _scheduler(queue, handle)
    runner = threading.Thread(target=scheduler.run, daemon=True)
    runner.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and len(queue.acked) + len(queue.nacked) < 3:
        time.sleep(0.02)
    scheduler.stop.set()
    runner.join(5)
    assert queue.acked == ["ok-1", "ok-2"]
    assert queue.nacked == ["bad-1"]


def test_a_small_task_finishes_while_a_long_one_runs() -> None:
    queue = _FakeQueue([_task("big", "big-full", mode="full")])
    release = threading.Event()
    started = threading.Event()
    finished: list[str] = []

    def handle(task: IndexTask) -> None:
        if task.source_id == "big":
            started.set()
            assert release.wait(10)
        finished.append(str(task.id))

    scheduler = _scheduler(queue, handle, lanes=2, live_lanes=1)
    runner = threading.Thread(target=scheduler.run, daemon=True)
    runner.start()
    assert started.wait(5)
    queue.put(_task("small", "small-edit"))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and "small-edit" not in finished:
        time.sleep(0.02)
    assert finished == ["small-edit"], "the edit waited for the full sync"
    release.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and len(finished) < 2:
        time.sleep(0.02)
    scheduler.stop.set()
    runner.join(5)
    assert finished == ["small-edit", "big-full"]


def _write(folder: Path, name: str, text: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(text.encode("utf-8"))


def _config(tmp_path: Path, queue: dict[str, Any]) -> PheasantConfig:
    workspace = tmp_path / "workspace"
    for index in range(2):
        _write(workspace / "a", f"a-{index}.md", f"# A {index}\n\nThe gateway rotates keys.\n")
    for index in range(24):
        _write(workspace / "b", f"b-{index}.md", f"# B {index}\n\nThe ledger closes nightly.\n")
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "lanes",
                "defaults": "standalone",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "sync": {
                "queue": queue,
                "concurrency": {
                    "lock_timeout_seconds": 5,
                    "index_lanes": 3,
                    "live_lanes": 1,
                    "max_parallel_files": 2,
                },
            },
            "sources": [
                {
                    "name": name,
                    "type": "markdown_folder",
                    "path": str(workspace / name),
                    "include": ["**/*.md"],
                }
                for name in ("a", "b")
            ],
        }
    )


def _sha(store: StateStore, source: str, path: str) -> str | None:
    rows = store.rows(
        "SELECT sha256 FROM artifacts WHERE source_id=? AND relative_path=?", (source, path)
    )
    return str(rows[0]["sha256"]) if rows else None


def test_an_edit_in_one_source_commits_during_another_sources_full_sync(
    tmp_path: Path, nats_queue_settings: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.sync.engine import SyncEngine

    config = _config(tmp_path, nats_queue_settings)
    assert lanes_enabled(config)
    engine = SyncEngine(config)
    store = engine.state
    try:
        for source in ("a", "b"):
            assert engine.sync_source(source, "incremental").status in {"completed", "healthy"}

        original = SyncEngine._prepare_item
        b_started = threading.Event()

        def slow(self: Any, connector: Any, source: Any, *args: Any, **kwargs: Any) -> Any:
            if source.name == "b":
                b_started.set()
                time.sleep(0.25)
            return original(self, connector, source, *args, **kwargs)

        monkeypatch.setattr(SyncEngine, "_prepare_item", slow)

        finished: dict[str, float] = {}

        def handle(task: IndexTask) -> None:
            result = engine.apply_index_task(task)
            assert result.status not in {"failed", "error"}, result
            finished[str(task.id)] = time.monotonic()

        queue = queue_from_config(config, store)
        assert queue is not None
        queue.publish(_task("b", "b-full", mode="full"))
        scheduler = LaneScheduler(
            queue,
            handle,
            owner="lanes-test",
            lanes=3,
            live_lanes=1,
            buffer=8,
            visibility_seconds=120,
            kb_of=lambda source: "lanes",
            stop=threading.Event(),
            keepalive=lambda task: contextlib.nullcontext(),
        )
        runner = threading.Thread(target=scheduler.run, daemon=True)
        runner.start()
        assert b_started.wait(30)

        before = _sha(store, "a", "a-0.md")
        _write(
            tmp_path / "workspace" / "a",
            "a-0.md",
            "# A 0\n\nThe gateway now rotates keys hourly.\n",
        )
        edited = time.monotonic()
        queue.publish(_task("a", "a-edit"))

        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and len(finished) < 2:
            time.sleep(0.05)
        scheduler.stop.set()
        runner.join(10)
        queue.close()

        assert set(finished) == {"a-edit", "b-full"}
        assert finished["a-edit"] < finished["b-full"], "the edit waited for b's full sync"
        assert finished["a-edit"] - edited < 24 * 0.25, "the edit took as long as b's full sync"
        after = _sha(store, "a", "a-0.md")
        assert after and after != before
        expected = hashlib.sha256(b"# A 0\n\nThe gateway now rotates keys hourly.\n").hexdigest()
        assert after == expected
        count = store.rows("SELECT COUNT(*) AS n FROM artifacts WHERE source_id='b'")[0]["n"]
        assert int(count) == 24
    finally:
        engine.close()


def test_the_beat_publishes_bulk_tasks_rather_than_syncing(
    tmp_path: Path, nats_queue_settings: dict[str, Any]
) -> None:
    from pheasant.sync.engine import SyncEngine

    config = _config(tmp_path, nats_queue_settings)
    engine = SyncEngine(config)
    store = engine.state
    try:
        results = publish_sources(engine, "incremental")
        assert [r.status for r in results] == ["queued", "queued"]
        assert all(r.details["priority"] == BULK for r in results)
        assert int(store.rows("SELECT COUNT(*) AS n FROM artifacts")[0]["n"]) == 0
        queue = queue_from_config(config, store)
        claimed = [queue.claim("t", visibility_seconds=30) for _ in range(2)]
        assert sorted(t.source_id for t in claimed) == ["a", "b"]
        assert all(priority_of(t) == BULK for t in claimed)
        for task in claimed:
            queue.ack(task)
        queue.close()
    finally:
        engine.close()


def test_the_writer_runs_lanes_side_by_side_and_keeps_each_task_id(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import io
    import json
    import sys

    from pheasant.sync import writer
    from pheasant.sync.engine import SyncResult

    both = threading.Barrier(2, timeout=10)
    seen: list[str] = []

    class Engine:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.config = SimpleNamespace(
                sync=SimpleNamespace(concurrency=SimpleNamespace(lock_timeout_seconds=0))
            )
            self._graph_loaded = False
            self.graph_builder = SimpleNamespace(graph=SimpleNamespace())

        def apply_index_task(self, task: Any, **kwargs: Any) -> SyncResult:
            seen.append(str(task.id))
            both.wait()
            return SyncResult(str(task.source_id), 1, 1, 0, 0, "completed", {})

        def close(self) -> None:
            pass

    monkeypatch.setattr("pheasant.sync.engine.SyncEngine", Engine)
    monkeypatch.setattr("pheasant.config.loader.load_config", lambda _: None)
    requests = [
        {
            "rid": rid,
            "source": source,
            "mode": "incremental",
            "full_scan": False,
            "payload": {"_task_id": f"idx-{source}"},
        }
        for rid, source in (("r1", "a"), ("r2", "b"))
    ]
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(json.dumps(r) + "\n" for r in requests)))
    writer.serve("unused.yaml", 2)
    reports = {}
    for line in capsys.readouterr().out.splitlines():
        event = json.loads(line)
        if "report" in event:
            reports[event["rid"]] = event["report"]["status"]
    assert reports == {"r1": "ok", "r2": "ok"}
    assert sorted(seen) == ["idx-a", "idx-b"]


def test_a_workspace_with_many_knowledge_bases_takes_one_turn_among_workspaces() -> None:
    workspaces = {"a1": "acme", "a2": "acme", "a3": "acme", "b1": "globex"}
    lanes = LaneScheduler(
        _FakeQueue(),
        lambda task: None,
        owner="test",
        lanes=16,
        live_lanes=1,
        buffer=32,
        visibility_seconds=60,
        kb_of=lambda source: source.split("~", 1)[0],
        stop=threading.Event(),
        keepalive=lambda task: contextlib.nullcontext(),
        workspace_of=lambda kb: workspaces[kb],
    )
    for source in ("a1~x", "a1~y", "a2~x", "a3~x", "b1~x", "b1~y"):
        lanes.admit(_task(source))
    order = []
    while (item := lanes.next()) is not None:
        order.append(item.source)
    assert order[:4] == ["a1~x", "b1~x", "a2~x", "b1~y"]
    assert sorted(order) == sorted(["a1~x", "a1~y", "a2~x", "a3~x", "b1~x", "b1~y"])


def test_one_workspace_rotates_knowledge_bases_as_before() -> None:
    lanes = _scheduler(_FakeQueue(), lambda task: None, lanes=16)
    for source in ("a1~x", "a1~y", "a2~x", "b1~x"):
        lanes.admit(_task(source))
    order = []
    while (item := lanes.next()) is not None:
        order.append(item.source)
    assert order == ["a1~x", "a2~x", "b1~x", "a1~y"]


def test_small_first_loads_go_ahead_of_large_ones() -> None:
    lanes = _scheduler(_FakeQueue(), lambda task: None, lanes=4, live_lanes=1)
    sizes = {"huge": 90_000, "repo": 3_000, "page": 1}
    lanes.size_of = lambda source: sizes[source]
    for source in ("huge", "repo", "page"):
        lanes.admit(_task(source))
    with lanes.cond:
        order = [lanes.next().source for _ in range(3)]
    assert order == ["page", "repo", "huge"]


def test_a_large_load_that_has_waited_goes_ahead_of_new_live_work() -> None:
    lanes = _scheduler(_FakeQueue(), lambda task: None, lanes=2, live_lanes=1)
    lanes.size_of = lambda source: 90_000 if source == "huge" else 0
    lanes.admit(_task("huge")).claimed -= 600
    lanes.admit(_task("edit"))
    with lanes.cond:
        assert lanes.next().source == "huge"
