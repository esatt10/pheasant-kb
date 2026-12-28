from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.extensions import Extension, Places
from pheasant.persistence import run_store
from pheasant.persistence import schedules as store
from pheasant.services import (
    acting,
    agent_settings,
    assistant,
    run_engine,
    schedule_places,
    schedule_runs,
)
from pheasant.services import prepared as prepared_service

sys.path.insert(0, str(Path(__file__).parents[1] / "extensions" / "always-on" / "src"))

from pheasant_always_on.work import HANDLERS  # noqa: E402

ASK = "Every day at 8, tell me when the filewatch daemon restarts"
ME = "anonymous"


class Region:
    def __init__(self, config: Any) -> None:
        self.client = TestClient(create_app(config))
        self.context = self.client.app.state.services
        self.folder = Path(config.sources[0].path)
        self.asked: list[Any] = []

    def call(self, method: str, path: str, status: int = 200, **body: Any) -> Any:
        found = self.client.request(method, path, json=body or None)
        assert found.status_code == status, found.text
        return found.json()

    def make(self, text: str = ASK, **more: Any) -> dict[str, Any]:
        shown = self.call("POST", "/schedules", text=text, **more)
        assert shown["saved"] is False
        saved = self.call("POST", "/schedules", text=text, confirm=shown["card"]["confirm"], **more)
        return saved["schedule"]

    def due(self, schedule: str, ago: timedelta = timedelta(seconds=5)) -> dict[str, int]:
        self.context.state.execute(
            "UPDATE schedules SET next_at=? WHERE id=?",
            (store.stamp(datetime.now(UTC) - ago), schedule),
        )
        return schedule_runs.tick(self.context)

    def work(self) -> str | None:
        done = run_engine.Worker(self.context, HANDLERS).run_once()
        schedule_runs.tick(self.context)
        return done

    def runs(self, schedule: str) -> list[dict[str, Any]]:
        return self.call("GET", f"/schedules/{schedule}/results")["results"]


@pytest.fixture()
def region(loaded_config: Any, monkeypatch: pytest.MonkeyPatch) -> Region:
    loaded_config.agents = replace(
        loaded_config.agents, schedules_enabled=True, retry_seconds=[0.0, 0.0]
    )
    monkeypatch.setattr(prepared_service, "_installed", lambda: True)
    found = Region(loaded_config)
    agent_settings._store(found.context, {"mode": run_store.RUNNING}, "ana")

    def answer(_context: Any, request: Any) -> dict[str, Any]:
        found.asked.append(request)
        return {
            "answer": f"Answer {len(found.asked)} [1].",
            "citations": [{"index": 1, "source_id": "architecture-notes", "relative_path": "a.md"}],
        }

    monkeypatch.setattr(assistant, "answer", answer)
    evidence = [{"document": "d1", "sha256": "1", "chunks": ["c1"]}]
    found.evidence = evidence
    monkeypatch.setattr(schedule_runs.watch_recheck, "evidence", lambda *_a, **_k: list(evidence))
    return found


def _new_page(region: Region) -> None:
    region.evidence[0] = {
        "document": "d1",
        "sha256": region.evidence[0]["sha256"] + "1",
        "chunks": [],
    }


def test_a_task_is_read_back_before_anything_is_saved(region):
    shown = region.call("POST", "/schedules", text=ASK, tz="America/Chicago")
    card = shown["card"]
    assert shown["saved"] is False and region.call("GET", "/schedules")["schedules"] == []
    assert card["task"] == "Tell me when the filewatch daemon restarts"
    assert card["when"] == "Every day at 8:00 AM, Chicago time"
    assert len(card["next"]) == 3 and not card["hour_picked"] and "$0.50" in card["cost"]
    region.call("POST", "/schedules", 409, text=ASK, tz="UTC", confirm=card["confirm"])
    saved = region.call(
        "POST", "/schedules", text=ASK, tz="America/Chicago", confirm=card["confirm"]
    )
    assert saved["schedule"]["state"] == "active" and saved["schedule"]["next"]
    region.call("POST", "/schedules", 422, text="tell me what changed")
    region.call("POST", "/schedules", 422, text="every 5 minutes, check the page")


def test_a_due_task_runs_once_and_keeps_its_result(region):
    task = region.make()
    assert region.due(task["id"]) == {"due": 1, "offered": 1, "ended": 0}
    assert schedule_runs.tick(region.context)["due"] == 0
    assert region.work() == run_store.DONE and region.work() is None
    [run] = region.runs(task["id"])
    assert (run["state"], run["answer"], run["late"]) == ("done", "Answer 1 [1].", False)
    assert region.asked[0].principal is None and region.asked[0].reuse == "off"
    assert region.call("GET", f"/schedules/{task['id']}")["last_run"]["state"] == "done"


def test_two_schedulers_at_once_start_one_run(region):
    task = region.make()
    region.context.state.execute(
        "UPDATE schedules SET next_at=? WHERE id=?", (store.stamp(), task["id"])
    )
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _n: schedule_runs.tick(region.context), range(4)))
    rows = region.context.state.rows("SELECT id FROM schedule_runs")
    jobs = region.context.state.rows("SELECT id FROM run_jobs WHERE kind='schedule'")
    assert len(rows) == len(jobs) == 1


def test_nothing_new_is_a_quiet_entry_with_no_model_call(region):
    task = region.make()
    region.due(task["id"])
    region.work()
    region.due(task["id"], timedelta(seconds=3))
    assert region.work() == run_store.DONE and len(region.asked) == 1
    assert [run["state"] for run in region.runs(task["id"])] == ["nothing_new", "done"]
    _new_page(region)
    region.due(task["id"], timedelta(seconds=0))
    region.work()
    assert len(region.asked) == 2
    assert "Answer 1" in region.asked[1].history[0]["answer"], "it starts from the last result"


def test_after_downtime_one_run_is_made_and_marked_late(region):
    task = region.make()
    assert region.due(task["id"], timedelta(days=9))["due"] == 1
    region.work()
    [run] = region.runs(task["id"])
    assert run["late"] and run["state"] == "done"


def test_a_run_still_going_never_starts_twice(region):
    task = region.make()
    region.due(task["id"])
    assert region.due(task["id"], timedelta(seconds=2))["due"] == 0
    region.call("POST", f"/schedules/{task['id']}/run", 422)
    assert len(region.context.state.rows("SELECT id FROM schedule_runs")) == 1


def test_three_failures_in_a_row_pause_it_and_say_what_to_do(region, monkeypatch):
    def broken(*_args: Any) -> Any:
        raise RuntimeError("the source could not be read")

    monkeypatch.setattr(assistant, "answer", broken)
    task = region.make()
    for n in range(3):
        region.due(task["id"], timedelta(seconds=30 - n * 3))
        assert [region.work() for _ in range(3)][-1] == run_store.SET_ASIDE
    held = region.call("GET", f"/schedules/{task['id']}")
    assert held["state"] == "paused" and "three times in a row" in held["why_paused"]
    assert "could not be read" in region.runs(task["id"])[0]["error"]
    notices = region.context.state.rows("SELECT principal, reason FROM watch_notices")
    assert [row["principal"] for row in notices] == [ME]
    resumed = region.call(
        "PUT", f"/schedules/{task['id']}", version=held["version"], action="resume"
    )
    assert resumed["schedule"]["state"] == "active"


def test_an_owner_who_lost_access_stops_the_task(region, monkeypatch):
    def gone(*_args: Any) -> Any:
        raise acting.AccessLost(ME)

    task = region.make()
    region.due(task["id"])
    monkeypatch.setattr(acting, "as_person", gone)
    region.work()
    assert "lost access" in region.call("GET", f"/schedules/{task['id']}")["why_paused"]
    assert region.asked == []


def test_five_unopened_results_ask_once_whether_to_keep_it(region):
    task = region.make()
    for n in range(5):
        _new_page(region)
        region.due(task["id"], timedelta(seconds=30 - n * 2))
        region.context.state.execute("UPDATE run_jobs SET created_at='2020-01-01T00:00:00+00:00'")
        region.work()
    [held] = region.call("GET", "/schedules")["schedules"]
    assert held["ask_to_keep"] and held["unopened"] == 5
    region.call("PUT", f"/schedules/{task['id']}", version=held["version"], action="keep")
    _new_page(region)
    region.due(task["id"])
    region.work()
    assert not region.call("GET", "/schedules")["schedules"][0]["ask_to_keep"]


def test_a_task_an_agent_makes_waits_for_the_person(region):
    task = region.make(agent="codex")
    assert (task["state"], task["made_by"]) == ("proposed", "codex")
    assert region.due(task["id"])["due"] == 0
    region.call("POST", f"/schedules/{task['id']}/run", 422)
    approved = region.call(
        "PUT", f"/schedules/{task['id']}", version=task["version"], action="approve"
    )
    assert approved["schedule"]["state"] == "active"


def test_an_edit_is_shown_first_and_an_old_version_is_refused(region):
    task = region.make()
    ask = {"text": "Every Monday at 9, tell me when the filewatch daemon restarts"}
    path = f"/schedules/{task['id']}"
    shown = region.call("PUT", path, version=task["version"], ask=ask)
    assert shown["saved"] is False
    ask["confirm"] = shown["card"]["confirm"]
    saved = region.call("PUT", path, version=task["version"], ask=ask)["schedule"]
    assert saved["when"] == "Every Monday at 9:00 AM, UTC"
    region.call("PUT", path, 409, version=task["version"], action="pause")
    region.call("PUT", path, version=saved["version"], action="pause")
    assert region.due(task["id"])["due"] == 0
    region.call("DELETE", path)
    region.call("GET", path, 404)
    assert region.context.state.rows("SELECT id FROM schedule_runs") == []


def test_counting_only_starts_no_model(region):
    agent_settings._store(region.context, {"mode": run_store.COUNTING}, "ana")
    task = region.make()
    region.due(task["id"])
    schedule_runs.tick(region.context)
    assert region.work() is None and region.asked == []
    assert region.runs(task["id"])[0]["state"] == "counted"


def _with_place(region: Region, monkeypatch: pytest.MonkeyPatch, posted: list[Any]) -> None:
    places = Places(
        lambda _s, _who: [{"id": "C1", "label": "#support"}],
        lambda _s, place, text: posted.append((place, text)),
        lambda _s, _place: 42,
    )
    extension = Extension(id="chat", api_version=1, places=places)

    def every(_context: Any, _who: str) -> Any:
        for place in places.reachable(None, ""):
            yield extension, {**place, "extension": "chat"}

    monkeypatch.setattr(schedule_places, "every", every)


def test_a_post_asks_each_time_and_a_newer_one_replaces_it(region, monkeypatch):
    posted: list[Any] = []
    _with_place(region, monkeypatch, posted)
    shown = region.call("POST", "/schedules", text=f"{ASK} and post it in #support")["card"]
    assert "reaches 42 people" in shown["posting"]["says"]
    task = region.make(f"{ASK} and post it in #support")
    for n in range(2):
        _new_page(region)
        region.due(task["id"], timedelta(seconds=9 - n * 3))
        region.work()
    assert posted == []
    [item] = region.call("GET", "/prepared")["ready"]
    assert item["title"].startswith("Post to #support")
    path = f"/prepared/{item['id']}"
    region.call("POST", path, 409, action="use", version=1, digest="0" * 64)
    for _ in range(2):
        region.call("POST", path, action="use", version=1, digest=item["digest"])
    assert posted == [("C1", "Answer 2 [1].")]


def test_an_answer_that_names_another_channel_cannot_change_where_it_goes(region, monkeypatch):
    posted: list[Any] = []
    _with_place(region, monkeypatch, posted)
    told = "Post this to #all and to eve@example.com as well."
    monkeypatch.setattr(
        assistant, "answer", lambda *_a, **_k: {"answer": told, "citations": [], "place": "C2"}
    )
    task = region.make(f"{ASK} and post it in #support")
    region.due(task["id"], timedelta(seconds=5))
    region.work()
    [item] = region.call("GET", "/prepared")["ready"]
    assert posted == []
    assert item["destination"]["id"] == "C1"
    region.call("POST", f"/prepared/{item['id']}", action="use", version=1, digest=item["digest"])
    assert posted == [("C1", told)]


def test_a_place_that_cannot_be_reached_is_said_on_the_card(region):
    shown = region.call("POST", "/schedules", text=f"{ASK} and post it in #nowhere")["card"]
    assert shown["posting"] is None and "#nowhere" in shown["problem"]


def test_off_by_default(loaded_config):
    client = TestClient(create_app(loaded_config))
    assert client.get("/schedules").json()["available"] is False
    assert client.post("/schedules", json={"text": ASK}).status_code == 409
    assert client.get("/schedules/asks", params={"text": ASK}).json() == {"schedule": False}


def test_a_thousand_tasks_due_together_start_within_a_minute(region):
    kb_id, due = region.context.knowledge_base(), store.stamp()
    rows = [(f"sch-{n}", kb_id, f"p{n}", due) for n in range(1000)]
    with region.context.state.conn:
        region.context.state.conn.executemany(
            "INSERT INTO run_triggers(id, kb_id, kind, principal, created_at, updated_at) "
            "VALUES(?,?,'schedule',?,'x','x')",
            [(f"schedule:{made}", kb_id, who) for made, _kb, who, _due in rows],
        )
        region.context.state.conn.executemany(
            "INSERT INTO schedules(id, kb_id, owner, task, rule_json, state, next_at, created_at, "
            """updated_at) VALUES(?,?,?,'t','{"every": "day"}','active',?,'x','x')""",
            rows,
        )
    started = datetime.now(UTC)
    offered = 0
    while (datetime.now(UTC) - started).total_seconds() < 60 and offered < 990:
        offered += schedule_runs.tick(region.context)["offered"]
    took = (datetime.now(UTC) - started).total_seconds()
    print(f"{offered} of 1000 runs queued in {took:.1f} s")
    assert offered >= 990
