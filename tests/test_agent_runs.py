from __future__ import annotations

import multiprocessing
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pheasant.assistant import providers
from pheasant.persistence import change_events, run_store, spend_book
from pheasant.persistence.change_events import Cause
from pheasant.persistence.run_store import Offer
from pheasant.persistence.state_store import StateStore
from pheasant.services import ServiceContext, agent_settings, run_engine
from pheasant.telemetry import spend
from pheasant.telemetry.usage import METER
from tests.test_usage_metering import _config

QUICK = {"join_seconds": 0.0, "claim_seconds": 1.0, "retry_seconds": [0.0, 0.0]}


def _context(tmp_path: Path, **settings: Any) -> ServiceContext:
    config = _config(tmp_path)
    config.agents = replace(config.agents, enabled=True, **{**QUICK, **settings})
    state = StateStore()
    state.migrate()
    METER.bind_for(config, state)
    spend.GUARD.bind(config, state)
    return ServiceContext(config=config, state=state, searcher=None, graph=None)


@pytest.fixture
def region(tmp_path: Path):
    context = _context(tmp_path)
    _run(context)
    yield context
    METER.unbind(context.state)
    spend.GUARD.unbind(context.state)
    context.state.close()


def _run(context: ServiceContext, mode: str = run_store.RUNNING, **more: Any) -> None:
    agent_settings._store(context, {"mode": mode, **more}, "ana")
    _trigger(context, "t1", "ana")


def _trigger(context: ServiceContext, trigger: str, who: str) -> None:
    run_store.add_trigger(context.state, context.config.knowledge_base_id, trigger, "test", who)


def _offer(item: str = "doc", version: str = "1", who: str = "ana", **more: Any) -> Offer:
    return Offer(
        trigger_id=more.pop("trigger", "t1"),
        kind=more.pop("kind", "prepare"),
        principal=who,
        item_id=item,
        version=version,
        **more,
    )


def _jobs(context: ServiceContext, columns: str = "state") -> list[Any]:
    return [
        tuple(dict(row).values()) if "," in columns else dict(row)[columns]
        for row in context.state.rows(f"SELECT {columns} FROM run_jobs ORDER BY created_at, id")
    ]


def _worker(context: ServiceContext, handler: Any, **more: Any) -> run_engine.Worker:
    return run_engine.Worker(context, {"prepare": handler, "schedule": handler}, **more)


def _nothing(_context: ServiceContext, _work: run_engine.Work) -> run_engine.Save:
    return lambda: {"ok": True}


def _ask(max_output_tokens: int = 1000) -> str:
    return providers.complete(
        "openai",
        api_key="k",
        system="s",
        prompt="p",
        model="gpt-6-luna",
        max_output_tokens=max_output_tokens,
    )


def _reply(output_tokens: int = 10) -> dict[str, Any]:
    return {
        "usage": {"prompt_tokens": 1, "completion_tokens": output_tokens},
        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
    }


def test_run_1_the_same_event_a_hundred_times_makes_one_result(region):
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _n: run_engine.offer(region, [_offer()]), range(100)))
    assert _jobs(region) == ["waiting"]
    done: list[str] = []

    def handler(_context, work):
        return lambda: done.append(work.claim.id) or {}

    workers = [_worker(region, handler) for _ in range(2)]
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda n: workers[n % 2].run_once(), range(6)))
    assert len(done) == 1 and _jobs(region) == ["done"]


def _hang(dsn: str, folder: str) -> None:
    os.environ["PHEASANT_STATE_DSN"] = dsn
    context = _context(Path(folder))

    def handler(_context, _work):
        Path(folder, "started").write_text("x")
        time.sleep(60)

    _worker(context, handler).run_once()


def test_run_1_a_worker_killed_halfway_loses_nothing(region, tmp_path):
    run_engine.offer(region, [_offer()])
    child = multiprocessing.get_context("spawn").Process(
        target=_hang, args=(region.state.backend.dsn, str(tmp_path))
    )
    child.start()
    deadline = time.monotonic() + 60
    while not (tmp_path / "started").exists():
        assert time.monotonic() < deadline and child.is_alive()
        time.sleep(0.05)
    child.kill()
    child.join(10)
    worker = _worker(region, _nothing)
    outcome = None
    while outcome is None and time.monotonic() < deadline:
        outcome = worker.run_once()
        time.sleep(0.1)
    assert outcome == "done"
    assert _jobs(region, "state,attempts") == [("done", 2)]


def test_a_replaced_worker_cannot_save(region):
    run_engine.offer(region, [_offer()])
    saved: list[str] = []

    def slow(context, work):
        with context.state.conn:
            context.state.conn.execute(
                "UPDATE run_jobs SET epoch=epoch+1 WHERE id=?", (work.claim.id,)
            )
        return lambda: saved.append("late") or {}

    assert _worker(region, slow).run_once() == "stale"
    assert saved == []


def test_run_4_a_yes_to_a_changed_item_is_refused_and_a_second_press_sends_nothing(region):
    sent: list[dict[str, Any]] = []
    version = {"now": "2"}

    def approve(seen: str) -> dict[str, Any]:
        return run_engine.approve(
            region, "item", seen, {"to": "ana"}, "ana", lambda: version["now"], sent.append
        )

    with pytest.raises(run_store.ItemChanged):
        approve("1")
    with ThreadPoolExecutor(4) as pool:
        states = list(pool.map(lambda _n: approve("2"), range(8)))
    assert len(sent) == 1
    assert sum(not state["already"] for state in states) == 1


def _changed(context: ServiceContext, items: list[str], sync: str, **more: Any) -> None:
    with context.state.conn:
        change_events.documents(
            context.state,
            [("docs", change_events.CHANGED, item, f"{item}-{sync}", "old") for item in items],
        )
        context.state.conn.execute(
            "UPDATE change_events SET sync_event=? WHERE sync_event IS NULL", (sync,)
        )


def test_run_5_a_thousand_changes_for_a_hundred_people_stay_inside_every_limit(region):
    people = [f"p{n}" for n in range(100)]
    for who in people:
        _trigger(region, f"t-{who}", who)

    def interested(events):
        for event in events:
            for who in people:
                yield _offer(
                    event["item_id"],
                    event["version"],
                    who,
                    trigger=f"t-{who}",
                    change=event["id"],
                )

    for sync in range(10):
        _changed(region, [f"doc-{sync}-{n}" for n in range(100)], f"s{sync}")
    started = time.monotonic()
    while run_engine.read_changes(region, interested):
        pass
    assert time.monotonic() - started < 30, "decided within 30 seconds"
    per_person = region.state.rows(
        "SELECT MAX(n) AS n FROM (SELECT COUNT(*) AS n FROM run_jobs GROUP BY principal) AS j"
    )
    assert int(per_person[0]["n"]) <= 4
    lines = region.state.rows(
        "SELECT principal, COUNT(*) AS lines, SUM(changes)::bigint AS n FROM run_digest "
        "GROUP BY principal"
    )
    assert len(lines) == 100 and all(int(row["lines"]) == 1 for row in lines)
    jobs = len(_jobs(region))
    assert sum(int(row["n"]) for row in lines) + jobs == 100_000, "nothing is lost"


def test_one_change_makes_at_most_twenty_jobs(region):
    people = [f"p{n}" for n in range(50)]
    for who in people:
        _trigger(region, f"t-{who}", who)
    tally = run_engine.offer(
        region, [_offer(who=who, trigger=f"t-{who}", change="ev") for who in people]
    )
    assert tally == {"queued": 20, "digest": 30}


def test_a_large_sync_and_an_old_change_only_reach_the_digest(region):
    def interested(events):
        return [_offer(e["item_id"], e["version"], change=e["id"]) for e in events]

    _changed(region, [f"d{n}" for n in range(201)], "big")
    assert run_engine.read_changes(region, interested) == {"digest": 201}
    _changed(region, ["old"], "small")
    region.state.execute(
        "UPDATE change_events SET recorded_at=? WHERE item_id='old'",
        ((datetime.now(UTC) - timedelta(hours=25)).isoformat(),),
    )
    assert run_engine.read_changes(region, interested) == {"digest": 1}
    assert _jobs(region) == []


def test_changes_to_one_item_join(region):
    context = region
    agent_settings._store(context, {"settings": {"join_seconds": 120}}, "ana")
    for version in ("1", "2", "3"):
        run_engine.offer(context, [_offer(version=version)])
    assert _jobs(context, "state,item_version,changes") == [("waiting", "3", 3)]
    assert _worker(context, _nothing).run_once() is None, "it waits for more changes"


def test_run_6_an_agents_own_finding_wakes_no_agent(region):
    def handler(context, _work):
        def save():
            with context.state.conn:
                change_events.record(context.state, "finding.shared", "doc", version="9")
            return {}

        return save

    run_engine.offer(region, [_offer()])
    assert _worker(region, handler).run_once() == "done"
    assert _worker(region, handler, agent="other").run_once() is None
    seen: list[Any] = []

    def interested(events):
        seen.extend(events)
        return [_offer(e["item_id"], e["version"], change=e["id"]) for e in events]

    run_engine.read_changes(region, interested)
    assert seen == [] and _jobs(region) == ["done"]
    deep = Cause("root", 2)
    assert run_engine.offer(region, [_offer("x", cause=deep)]) == {"own_change": 1}


def test_run_7_a_job_that_always_fails_is_tried_three_times_and_then_its_trigger_pauses(region):
    tries: list[str] = []

    def broken(_context, work):
        tries.append(work.claim.item_id)
        raise RuntimeError("no")

    worker = _worker(region, broken)
    for item in ("a", "b", "c"):
        run_engine.offer(region, [_offer(item)])
        while worker.run_once():
            pass
    assert tries == ["a"] * 3 + ["b"] * 3 + ["c"] * 3
    trigger = region.state.rows("SELECT state, pause_reason FROM run_triggers WHERE id='t1'")
    assert dict(trigger[0]) == {"state": "paused", "pause_reason": "failures"}
    notices = region.state.rows("SELECT principal, reason FROM watch_notices")
    assert [dict(row) for row in notices] == [{"principal": "ana", "reason": "trigger_paused"}]
    assert run_engine.offer(region, [_offer("d")]) == {"digest": 1}
    _trigger(region, "t2", "ana")
    assert run_engine.offer(region, [_offer("d", trigger="t2", kind="schedule")]) == {"queued": 1}
    assert _worker(region, _nothing).run_once() == "done"


def test_run_9_without_a_price_or_metering_no_model_is_called(region, monkeypatch):
    sent: list[int] = []
    monkeypatch.setattr(providers, "_http_json", lambda *a, **k: sent.append(1) or _reply())

    def handler(_context, _work):
        _ask()
        return lambda: {}

    region.config.observability.usage = False
    run_engine.offer(region, [_offer("a")])
    assert _worker(region, handler).run_once() == "unmetered"
    region.config.observability.usage = True
    monkeypatch.setattr(spend.GUARD, "price_of", lambda _model: None)
    run_engine.offer(region, [_offer("b")])
    assert _worker(region, handler).run_once() == "unpriced"
    assert sent == [] and _jobs(region) == ["stopped", "stopped"]


def test_run_10_pause_stops_the_next_call_and_drops_the_late_result(region, monkeypatch):
    sent: list[float] = []
    saved: list[int] = []
    monkeypatch.setattr(
        providers, "_http_json", lambda *a, **k: sent.append(time.monotonic()) or _reply()
    )

    def handler(context, _work):
        _ask()
        agent_settings.pause_person(context, "ana", True)
        try:
            _ask()
        except Exception:
            pass
        return lambda: saved.append(1) or {}

    run_engine.offer(region, [_offer()])
    assert _worker(region, handler).run_once() == "paused"
    assert len(sent) == 1 and saved == []
    assert _worker(region, handler).run_once() is None, "nothing starts while paused"
    agent_settings.pause_person(region, "ana", False)
    assert _jobs(region, "state,attempts") == [("waiting", 0)]


def test_run_11_a_crash_while_sending_is_not_sure_and_never_sent_again(region):
    row, fresh = run_store.approve(
        region.state, "kb", "item", "1", {"to": "ana"}, "ana", lambda: "1"
    )
    assert fresh and row["state"] == "sending"
    assert run_store.unclear_sends(region.state, older_than_seconds=-1) == 1
    again = run_engine.approve(
        region, "item", "1", {"to": "ana"}, "ana", lambda: "1", lambda _r: pytest.fail("sent")
    )
    assert again["state"] == "not_sure" and again["already"]


def test_one_items_budget_covers_every_try(region, monkeypatch):
    region.config.agents = replace(region.config.agents, item_limit=0.01)
    monkeypatch.setattr(providers, "_http_json", lambda *a, **k: _reply(1000))

    def handler(_context, _work):
        _ask(1000)
        raise RuntimeError("after paying")

    run_engine.offer(region, [_offer()])
    worker = _worker(region, handler)
    outcomes = [worker.run_once() for _ in range(3)]
    assert outcomes[0] == "waiting" and outcomes[-1] == "budget", outcomes
    booked = region.state.rows(
        "SELECT spent_micros, reserved_micros FROM spend_buckets WHERE bucket LIKE 'job:%'"
    )
    assert int(booked[0]["spent_micros"]) <= 10_000 and int(booked[0]["reserved_micros"]) == 0


def test_a_full_daily_limit_stops_new_work_and_says_so_once(region):
    current = agent_settings.rules(region)
    day = agent_settings.shared_buckets(region, current, "ana")[0]
    spend_book.close(region.state, spend_book.take(region.state, [day], 900_000, kind="x"), 900_000)
    for item in ("a", "b"):
        run_engine.offer(region, [_offer(item)])
        _worker(region, _nothing).run_once()
    reasons = region.state.rows("SELECT reason, COUNT(*) AS n FROM watch_notices GROUP BY reason")
    assert [(row["reason"], int(row["n"])) for row in reasons] == [("budget_most", 1)]
    spend_book.close(region.state, spend_book.take(region.state, [day], 100_000, kind="x"), 100_000)
    assert run_engine.offer(region, [_offer("c")]) == {"digest": 1}


def test_only_two_jobs_run_at_once_and_four_start_in_an_hour(region):
    tally = run_engine.offer(region, [_offer(f"d{n}") for n in range(6)])
    assert tally == {"queued": 4, "digest": 2}
    running, most, lock = 0, 0, threading.Lock()

    def handler(_context, _work):
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        time.sleep(0.3)
        with lock:
            running -= 1
        return lambda: {}

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _n: _worker(region, handler).run_once(), range(8)))
    assert most == 2


def test_switching_on_counts_for_a_day_and_calls_nothing(tmp_path):
    context = _context(tmp_path)
    _trigger(context, "t1", "ana")
    assert run_engine.offer(context, [_offer()]) == {"off": 1}
    with pytest.raises(agent_settings.AgentsNotReady):
        agent_settings.set_mode(context, "running", "ana")
    agent_settings.set_mode(context, "counting", "ana")
    assert run_engine.offer(context, [_offer(), _offer("two")]) == {"counted": 2}
    assert _worker(context, _nothing).run_once() is None
    trial = agent_settings.describe(context)["trial"]
    assert (trial["jobs"], trial["at_most_cost"], trial["model_calls"]) == (2, 0.5, 0)
    with pytest.raises(agent_settings.AgentsNotReady):
        agent_settings.set_mode(context, "running", "ana")
    since = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
    agent_settings._store(context, {"counting_since": since}, "ana")
    assert agent_settings.set_mode(context, "running", "ana")["mode"] == "running"
    context.state.close()


def test_agents_ship_switched_off():
    from pheasant.config import flagship
    from pheasant.config.schema import PheasantConfig

    for config in (PheasantConfig(), flagship.default_config()):
        assert not config.agents.enabled and not config.agents.schedules_enabled


def test_an_indexed_and_a_removed_document_each_write_one_event(region):
    from tests.test_change_events import index

    index(region.state, "one", "a")
    index(region.state, "one", "a")
    index(region.state, "one", "b")
    region.state.delete_artifacts(["one"])
    rows = region.state.rows("SELECT kind, version, previous FROM change_events ORDER BY seq")
    assert [tuple(dict(row).values()) for row in rows] == [
        ("document.added", "a", ""),
        ("document.changed", "b", "a"),
        ("document.removed", "", "b"),
    ]
