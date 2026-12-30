# ruff: noqa: F811
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from pheasant import schedule_events as events
from pheasant.assistant import request_reader as reader
from pheasant.assistant import schedule_words
from pheasant.persistence import change_events, run_store, step_lists
from pheasant.persistence import schedules as store
from pheasant.persistence.change_events import Cause
from pheasant.schedule_rule import EVENT, sentence
from pheasant.services import (
    agent_sessions,
    agent_settings,
    manage_talk,
    schedule_runs,
    schedule_steps,
    step_cards,
)
from pheasant.sync import failures
from tests.test_schedules import Region, region  # noqa: F401

SOURCE = "architecture-notes"
PAUSE = {"do": "pause_source", "source": SOURCE}
RESUME = {"do": "resume_source", "source": SOURCE}
NOW = datetime(2026, 12, 28, 12, tzinfo=UTC)


@pytest.fixture()
def acting(region: Region) -> Region:
    agent_settings.update(region.context, {"schedules_act": True, "join_seconds": 0}, "ana")
    return region


def _runs(region: Region) -> int:
    return int(region.context.state.rows("SELECT COUNT(*) AS n FROM schedule_runs")[0]["n"])


def _paused(region: Region) -> bool:
    row = region.context.state.get_source(SOURCE)
    config = row.get("config") or row
    return '"paused": true' in str(config.get("config_json") or config).replace("True", "true")


def _changed(region: Region, kind: str = change_events.ADDED, source: str = SOURCE) -> None:
    with region.context.state.conn:
        change_events.record(region.context.state, kind, f"file:{source}:new.md", source_id=source)
    _settled(region)


def _settled(region: Region) -> None:
    state = region.context.state
    until = time.monotonic() + 60
    while state.rows(
        "SELECT 1 FROM change_events WHERE txid >= txid_snapshot_xmin(txid_current_snapshot())"
    ):
        assert time.monotonic() < until, "another transaction on this server never ended"
        time.sleep(0.05)


def _due_now(region: Region) -> dict[str, int]:
    _settled(region)
    return schedule_runs.tick(region.context, datetime.now(UTC) + timedelta(seconds=2))


def _on(region: Region, on: str = events.ADDED, about: str = SOURCE, **more: Any) -> dict[str, Any]:
    rule = {"every": EVENT, "on": on, "about": about}
    return region.make("", task="Tell me what is new", rule=rule, **more)


def test_steps_are_refused_until_an_admin_lets_schedules_change_things(region):
    ask = {"task": "Pause it", "rule": {"every": "day"}, "steps": [PAUSE]}
    found = region.call("POST", "/schedules", 409, **ask)
    assert found["code"] == "SCHEDULES_ONLY_READ" and "Admin" in found["detail"]


def test_sch_1_a_sixth_step_is_refused(acting):
    ask = {"task": "Pause it", "rule": {"every": "day"}}
    found = acting.call("POST", "/schedules", 409, **ask, steps=[PAUSE, RESUME] * 3)
    assert found["code"] == "SCHEDULE_STEP_LIMIT"
    assert "at most 5 things. This one has 6" in found["detail"]
    assert acting.make("", **ask, steps=[PAUSE, RESUME, PAUSE, RESUME, PAUSE])["steps"][0] == PAUSE


def test_the_card_lists_each_step_and_which_ones_ask_first(acting):
    ask = {"task": "Tidy", "rule": {"every": "day"}}
    remove = {"do": "remove_source", "source": SOURCE}
    card = acting.call("POST", "/schedules", **ask, steps=[PAUSE, remove])["card"]
    assert [(one["level"], one["asks_first"]) for one in card["does"]] == [(3, False), (5, True)]
    assert all(SOURCE in one["says"] for one in card["does"])
    assert "No AI model" in card["cost"] and "asks you first" in card["may_do_alone"]


def test_sch_4_saved_steps_replay_with_every_model_off(acting, monkeypatch):
    task = acting.make(f"Every day at 8, pause syncing {SOURCE}")
    assert task["steps"] == [PAUSE]

    def no_model(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a saved step was planned again")

    monkeypatch.setattr(schedule_steps.request_plan, "read", no_model)
    acting.due(task["id"])
    assert acting.work() == run_store.DONE
    [run] = acting.runs(task["id"])
    assert run["outcome"] == schedule_steps.CHECKED and run["did"][0]["state"] == "done"
    assert _paused(acting) and acting.asked == []
    step = acting.call("GET", f"/agent/steps/{run['did'][0]['step']}")
    assert step["trigger"] == "scheduled" and step["approval"]["how"] == "saved"
    acting.call("POST", f"/agent/steps/{run['did'][0]['step']}/undo")
    assert not _paused(acting)


def test_a_delete_step_asks_and_only_once_a_day(acting):
    remove = {"do": "remove_source", "source": SOURCE}
    task = acting.make("", task="Remove it", rule={"every": "hours"}, steps=[remove])
    for ago in (60, 5):
        acting.due(task["id"], timedelta(seconds=ago))
        assert acting.work() == run_store.DONE
    second, first = acting.runs(task["id"])
    assert first["outcome"] == schedule_steps.WAITING and first["did"][0]["approval"]
    assert second["did"][0]["says"] == schedule_steps.ASKED_ALREADY
    waiting = acting.call("GET", "/approvals")["approvals"]
    assert [one["id"] for one in waiting] == [first["did"][0]["approval"]]
    assert acting.context.state.get_source(SOURCE)


def test_a_step_that_fails_stops_the_rest_and_says_so(acting, monkeypatch):

    def broken(context: Any, action: dict[str, Any]) -> dict[str, Any]:
        raise manage_talk.InvalidRequest("the host said no")

    monkeypatch.setitem(manage_talk._DO, "resume_source", broken)
    task = acting.make("", task="Tidy", rule={"every": "day"}, steps=[PAUSE, RESUME, PAUSE])
    acting.due(task["id"])
    acting.work()
    [run] = acting.runs(task["id"])
    assert run["outcome"] == schedule_steps.PARTLY and len(run["did"]) == 2
    assert "the host said no" in run["did"][1]["says"]


def test_run_1_two_servers_do_each_step_once_and_a_crash_is_not_repeated(acting):
    task = acting.make("", task="Tidy", rule={"every": "day"}, steps=[PAUSE, RESUME])
    acting.due(task["id"])
    state = acting.context.state
    run_id = str(state.rows("SELECT id FROM schedule_runs")[0]["id"])
    list_id = f"ls_{run_id}"
    context = acting.context
    with agent_sessions.agent_session.bound(None):
        held = agent_sessions.open_for(context, task["id"], agent_sessions.AGENT, "schedule")
    given = [reader.Step(one["do"], {"source": SOURCE}, settled=True) for one in (PAUSE, RESUME)]
    scope = schedule_steps.scope_of(context)
    step_cards.prepare(context, given, scope, held["id"], trigger="scheduled", list_id=list_id)
    step_lists.press(state, list_id, [1, 2], {}, {})
    with ThreadPoolExecutor(8) as pool:
        taken = list(pool.map(lambda n: step_lists.claim(state, list_id, f"c{n}"), range(8)))
    [(claimed, _)] = [one for one in taken if one is not None]
    with ThreadPoolExecutor(8) as pool:
        begun = [
            pool.submit(step_lists.begin_step, state, list_id, claimed["claim"], 1)
            for _ in range(8)
        ]
    assert [one.result() for one in begun].count(True) == 1
    state.execute("UPDATE agent_lists SET updated_at='2026-01-01' WHERE id=?", (list_id,))
    assert acting.work() == run_store.DONE
    [run] = acting.runs(task["id"])
    assert run["did"][0]["state"] == schedule_steps.UNSURE and len(run["did"]) == 1
    assert run["outcome"] == schedule_steps.PARTLY


def test_sch_3_a_change_elsewhere_starts_no_run_and_no_model(acting):
    task = _on(acting)
    assert task["when"] == f"When a document is added to {SOURCE}" and task["next"] is None
    _due_now(acting)
    _changed(acting, source="another-source")
    _changed(acting, change_events.CHANGED)
    _due_now(acting)
    assert _due_now(acting)["due"] == 0 and _runs(acting) == 0 and acting.asked == []


def test_many_changes_join_into_one_run(acting):
    task = _on(acting)
    _due_now(acting)
    agent_settings.update(acting.context, {"join_seconds": 30}, "ana")
    for _n in range(25):
        _changed(acting)
    for _look in range(3):
        assert _due_now(acting)["due"] == 0
        time.sleep(0.2)
    schedule_runs.tick(acting.context, datetime.now(UTC) + timedelta(seconds=90))
    assert acting.work() == run_store.DONE
    [run] = acting.runs(task["id"])
    assert run["started_by"] == 25 and len(acting.asked) == 1 and not run["late"]
    assert acting.call("GET", f"/schedules/{task['id']}")["state"] == "active"


def test_changes_during_a_run_start_one_more_after_it(acting):
    task = _on(acting)
    _due_now(acting)
    _changed(acting)
    _due_now(acting)
    _due_now(acting)
    _changed(acting)
    _due_now(acting)
    _due_now(acting)
    assert _runs(acting) == 1
    acting.work()
    schedule_runs.tick(acting.context, datetime.now(UTC) + timedelta(seconds=90))
    assert len(acting.runs(task["id"])) == 2


def test_sch_8_a_schedule_never_starts_itself_and_a_chain_stops_after_two(acting):
    mine, other = _on(acting), _on(acting, events.ANY)
    _due_now(acting)
    own = Cause("start", 1, "always-on", chain=f"schedule:{mine['id']}")
    with change_events.caused_by(own):
        _changed(acting)
    _due_now(acting)
    _due_now(acting)
    held = {
        str(row["schedule_id"]) for row in acting.context.state.rows("SELECT * FROM schedule_runs")
    }
    assert held == {other["id"]}
    acting.work()
    with change_events.caused_by(Cause("start", 2, chain="schedule:sch-x schedule:sch-y")):
        _changed(acting)
    _due_now(acting)
    _due_now(acting)
    assert _runs(acting) == 1


def test_a_runs_own_changes_carry_its_name(acting, monkeypatch):
    seen: list[Any] = []
    monkeypatch.setitem(
        manage_talk._DO,
        "pause_source",
        lambda *_a: seen.append(change_events.stamp_cause({})) or {"says": "Paused."},
    )
    task = acting.make("", task="Tidy", rule={"every": "day"}, steps=[PAUSE])
    acting.due(task["id"])
    acting.work()
    [payload] = seen
    cause = change_events.carried(payload[change_events.PAYLOAD_KEY])
    assert cause is not None and cause.chain == f"schedule:{task['id']}" and cause.depth == 1


def test_nothing_happened_runs_only_when_nothing_did(acting):
    rule = {"every": "day", "unless": events.ADDED, "about": SOURCE}
    task = acting.make("", task="Tell me the notes are late", rule=rule)
    assert "only if nothing was added" in task["when"]
    _changed(acting)
    acting.due(task["id"])
    assert _runs(acting) == 0
    acting.context.state.execute("DELETE FROM change_events")
    acting.due(task["id"])
    assert _runs(acting) == 1


def test_a_schedule_ends_after_ninety_days_and_renewing_counts(acting):
    task = _on(acting)
    ends = datetime.fromisoformat(task["ends"])
    assert timedelta(days=89) < ends - datetime.now(UTC) <= timedelta(days=90)
    store.end_old(acting.context.state, 90, datetime.now(UTC) + timedelta(days=91))
    ended = acting.call("GET", f"/schedules/{task['id']}")
    assert ended["state"] == "finished" and "last day" in ended["why_paused"]
    agent_settings.update(acting.context, {"schedules_per_person": 1}, "ana")
    _on(acting, events.CHANGED)
    path = f"/schedules/{task['id']}"
    full = acting.call("PUT", path, 409, version=ended["version"], action="renew")
    assert full["code"] == "SCHEDULE_LIMIT"
    agent_settings.update(acting.context, {"schedules_per_person": 2}, "ana")
    kept = acting.call("PUT", path, version=ended["version"], action="renew")["schedule"]
    assert kept["state"] == "active" and kept["ends"] > store.stamp()


def test_sch_1_an_agent_cannot_propose_past_the_limit(acting):
    agent_settings.update(acting.context, {"schedules_per_person": 1}, "ana")
    _on(acting)
    ask = {"text": "Every day at 8, tell me what changed", "agent": "helper"}
    card = acting.call("POST", "/schedules", **ask)["card"]
    found = acting.call("POST", "/schedules", 409, **ask, confirm=card["confirm"])
    assert "You use 1 of 1. Delete or merge one first." in found["detail"]


def test_a_failed_sync_and_its_recovery_are_each_said_once(acting):
    state = acting.context.state
    [source] = [one for one in acting.context.config.sources if one.name == SOURCE]
    for _turn in range(3):
        failures.note(state, source, SOURCE, "http 401")
    failures.clear(state, SOURCE)
    failures.clear(state, SOURCE)
    kinds = [str(row["kind"]) for row in state.rows("SELECT kind FROM change_events ORDER BY seq")]
    assert [k for k in kinds if k.startswith("sync.")] == ["sync.failed", "sync.recovered"]


@pytest.mark.parametrize(
    ("text", "on", "about", "task"),
    (
        ("When a document is added to handbook, tell me what it says", "added", "handbook", "Tell"),
        ("Tell me when a new page is added to the daily notes", "added", "daily notes", "Tell"),
        ("Whenever handbook changes, summarize it", "touched", "handbook", "Summarize"),
        ("when the sync of handbook fails, tell me why", "sync_failed", "handbook", "Tell"),
        ("Tell me when a watched answer changes", "answer", "", "Tell"),
        ("When two sources disagree, list both sides", "conflict", "", "List"),
        ("When anything is added to this knowledge base, pause handbook", "added", "", "Pause"),
        ("When a knowledge base is about to expire, tell me", "expiring", "", "Tell"),
    ),
)
def test_an_event_is_read_from_words_without_a_model(text, on, about, task):
    assert schedule_words.asks(text)
    found = schedule_words.read(text, "UTC", NOW)
    assert found is not None and found.rule.every == EVENT
    assert (found.rule.on, found.rule.about) == (on, about) and found.task.startswith(task)
    assert sentence(found.rule).startswith("When ")


@pytest.mark.parametrize(
    "text",
    (
        "When was the handbook changed?",
        "When a deploy fails, what does the runbook say?",
        "What happens when a document is added to handbook?",
        "How does it work when sources disagree",
    ),
)
def test_a_question_with_when_in_it_stays_a_question(text):
    assert not schedule_words.asks(text)


def test_if_nothing_was_added_by_a_time_is_read_from_words():
    said = "If nothing was added to handbook by 9 am every Monday, tell me"
    assert schedule_words.asks(said)
    found = schedule_words.read(said, "UTC", NOW)
    assert (found.rule.every, found.rule.days, found.rule.time) == ("week", (0,), "09:00")
    assert (found.rule.unless, found.rule.about, found.task) == ("added", "handbook", "Tell me")


FAILED_SET = "ready:read-failed-again"


def _failed(region: Region, status: str) -> None:
    region.context.state.execute("UPDATE sources SET last_status=? WHERE name=?", (status, SOURCE))


def test_set_3_a_set_is_one_schedule_and_finds_its_things_at_each_run(acting, monkeypatch):
    synced = []
    monkeypatch.setitem(
        manage_talk._DO,
        "sync_source",
        lambda _context, action: synced.append(action["source"]) or {"says": "Reading it."},
    )
    task = acting.make("Every day at 8, run Read again whatever failed")
    [step] = task["steps"]
    assert (step["do"], step["set"], step["version"]) == ("sets.run", FAILED_SET, 1)
    assert "every source that failed" in task["does"][0]["says"] if task.get("does") else True
    acting.due(task["id"], timedelta(seconds=60))
    assert acting.work() == run_store.DONE
    [quiet] = acting.runs(task["id"])
    assert quiet["did"][0]["says"] == "There was nothing to do." and synced == []
    _failed(acting, "failed")
    acting.due(task["id"], timedelta(seconds=5))
    assert acting.work() == run_store.DONE
    assert synced == [SOURCE]
    counted = acting.call("GET", "/schedules")["schedules"]
    assert len(counted) == 1


def _keep(region: Region, name: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
    return region.call("POST", "/agent/sets", name=name, steps=steps)


def test_set_3_a_set_on_a_schedule_holds_five_steps_at_most(acting):
    held = _keep(acting, "Long one", [PAUSE, RESUME] * 3)
    ask = {"task": "Long one", "rule": {"every": "day"}}
    given = [{"do": "sets.run", "set": held["id"]}]
    found = acting.call("POST", "/schedules", 409, **ask, steps=given)
    assert found["code"] == "SCHEDULE_STEP_LIMIT"
    both = [*given, PAUSE]
    assert "not both" in acting.call("POST", "/schedules", 422, **ask, steps=both)["detail"]


def test_set_3_a_set_that_changed_since_does_not_run_by_itself(acting):
    held = _keep(acting, "Calm it", [{"do": "pause_source", "source": "{source}"}])
    given = [{"do": "sets.run", "set": held["id"], "with": {"source": SOURCE}}]
    ask = {"task": "Calm it", "rule": {"every": "day"}}
    card = acting.call("POST", "/schedules", **ask, steps=given)["card"]
    assert SOURCE in card["does"][0]["says"]
    task = acting.make("", **ask, steps=given)
    acting.call("PUT", f"/agent/sets/{held['id']}", version=1, about="Now with a word")
    acting.due(task["id"])
    acting.work()
    [run] = acting.runs(task["id"])
    assert run["outcome"] == schedule_steps.NOT_DONE and "changed since" in run["did"][0]["says"]
    assert not _paused(acting)
