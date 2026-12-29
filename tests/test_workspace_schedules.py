# ruff: noqa: F811
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.persistence import run_store, workspace_scope
from pheasant.persistence import schedules as store
from pheasant.security import workers
from pheasant.security.authorization import allowed
from pheasant.security.identity import current_identity
from pheasant.services import (
    acting,
    agent_settings,
    kb_scope,
    run_engine,
    schedule_runs,
    schedule_steps,
    workspace_agent,
)
from tests.test_agent_approvals import _fill, _mcp, notes  # noqa: F401
from tests.test_agent_runs_api import _send, offered  # noqa: F401
from tests.test_agent_sessions import _call, region, shared  # noqa: F401
from tests.test_private_visibility import KB
from tests.test_schedules import HANDLERS

pytestmark = pytest.mark.module_database
PATH, AGENT = "/k/temp/schedules", "/agent/workspace"
PAUSE = {"do": "pause_source", "source": "temp~scratch"}
REMOVE = {"do": "remove_source", "source": "temp~scratch"}
BODY = {"task": "Rest scratch", "rule": {"every": "day", "time": "08:00"}, "workspace": True}
SAID = "for the workspace, every day at 8, pause syncing scratch"


@pytest.fixture
def ready(notes: dict[str, Any], offered: Any) -> Any:
    context = notes["client"].app.state.services
    context.config.agents.schedules_enabled = True
    on = {"schedules_act": True, "workspace_schedules": True, "retry_seconds": [0.0, 0.0]}
    with workspace_scope.system():
        agent_settings.update(context, on, "op")
        agent_settings._store(context, {"mode": run_store.RUNNING}, "op")
    notes["context"] = context
    _fill(notes, 1)
    yield notes
    workers.require_names(False)
    context.config.agents.schedules_enabled = False
    with workspace_scope.system():
        for table in ("schedule_runs", "schedules", "run_jobs"):
            notes["state"].execute(f"DELETE FROM {table}")
        notes["state"].execute("DELETE FROM region_settings WHERE section='workspace_agent'")


def _agent(region: dict[str, Any], who: str = "op", **changes: Any) -> dict[str, Any]:
    given = {"answer": True, "may": ["pause_source"], "knowledge_bases": ["temp"], **changes}
    return _call(region, "PUT", AGENT, who, given)


def _saved(region: dict[str, Any], who: str = "op", **more: Any) -> dict[str, Any]:
    body = {**BODY, "steps": [PAUSE], **more}
    card = _call(region, "POST", PATH, who, body)["card"]
    return _call(region, "POST", PATH, who, {**body, "confirm": card["confirm"]})["schedule"]


def _run(region: dict[str, Any], schedule: str) -> str | None:
    context = region["context"]
    with workspace_scope.system():
        context.state.execute(
            "UPDATE schedules SET next_at=? WHERE id=?",
            (store.stamp(datetime.now(UTC) - timedelta(seconds=5)), schedule),
        )
        with workers.act_as(workers.AGENT_JOBS):
            schedule_runs.tick(context)
            done = run_engine.Worker(context, HANDLERS).run_once()
            schedule_runs.tick(context)
    return done


def test_it_starts_with_no_rights_and_nobody_answering(ready):
    told = _call(ready, "GET", AGENT, "op")
    assert told["may"] == [] and told["knowledge_bases"] == [] and told["people"] == []
    assert told["most"] == 30
    offered = {one["do"] for one in told["actions"]}
    assert "pause_source" in offered and "show_knowledge_base" not in offered
    refused = _call(ready, "POST", PATH, "op", {**BODY, "steps": [PAUSE]}, 409)
    assert "nobody answers" in refused["detail"]
    _agent(ready, may=[], knowledge_bases=["temp"])
    refused = _call(ready, "POST", PATH, "op", {**BODY, "steps": [PAUSE]}, 403)
    assert "sources.manage" in refused["detail"]


def test_only_an_admin_sees_or_makes_them_on_every_door(ready):
    _agent(ready)
    held = _saved(ready)
    for who in ("dana", "eve"):
        _call(ready, "GET", AGENT, who, status=403)
        _call(ready, "GET", f"{PATH}?workspace=true", who, status=403)
        _call(ready, "POST", PATH, who, {**BODY, "steps": [PAUSE]}, 403)
        _call(ready, "GET", f"{PATH}/{held['id']}", who, status=404)
        given = {"ask": "Every day at 8, rest", "agent": "helper", "workspace": True}
        assert "security.manage" in _mcp(ready, who, "create_schedule", given)["error"]
    assert ready["client"].get(AGENT).status_code == 401
    assert ready["client"].get(f"{PATH}?workspace=true").status_code == 401
    listed = _mcp(ready, "op", "list_schedules", {"workspace": True, "knowledge_base": "temp"})
    assert "schedules" in listed, listed
    held = _call(ready, "PUT", "/agent/address", "dana", {"enabled": True})
    reply = _send(ready, held["address"], "dana", SAID)
    assert "Proposed" not in reply.text
    assert _call(ready, "GET", f"{PATH}?workspace=true", "op")["used"] == 1
    _call(ready, "PUT", "/agent/address", "dana", {"enabled": False})


def test_sch_6_a_key_saves_one_and_can_widen_approve_or_raise_nothing(ready):
    _agent(ready)
    workers.require_names(True)
    held = _saved(ready, "token")
    assert held["state"] == "active"
    for body in ({"may": ["pause_source", "resume_source"]}, {"answer": True}):
        assert _call(ready, "PUT", AGENT, "token", body, 403)["code"] == "PERSON_NEEDED"
    for change in ({"schedules_per_workspace": 60}, {"workspace_daily_limit": 9.0}):
        path = "/agent/settings"
        assert _call(ready, "PUT", path, "token", {"settings": change}, 403)["code"] == (
            "PERSON_NEEDED"
        )


def test_it_runs_as_itself_and_never_as_the_admin_who_saved_it(ready, monkeypatch):
    _agent(ready)
    held = _saved(ready)
    seen: list[Any] = []
    real = schedule_steps.run

    def watched(*args: Any) -> Any:
        seen.append((current_identity().principal, allowed("security.manage")))
        return real(*args)

    monkeypatch.setattr(schedule_steps, "run", watched)
    assert _run(ready, held["id"]) == run_store.DONE
    assert seen[0][0].startswith("workspace-agent:") and seen[0][1] is False
    [run] = _call(ready, "GET", f"{PATH}/{held['id']}/results", "op")["results"]
    assert run["outcome"] == schedule_steps.CHECKED, run
    session = _call(ready, "GET", f"/agent/sessions/{run['session']}", "op")
    assert session["steps"][-1]["trigger"] == "scheduled"
    _call(ready, "GET", f"/agent/sessions/{run['session']}", "dana", status=404)


def test_a_right_taken_away_stops_the_next_run(ready):
    _agent(ready)
    held = _saved(ready)
    _agent(ready, may=["resume_source"])
    _run(ready, held["id"])
    [run] = _call(ready, "GET", f"{PATH}/{held['id']}/results", "op")["results"]
    assert run["outcome"] == schedule_steps.NOT_DONE and "not ticked" in run["did"][0]["says"]


def test_a_delete_waits_for_the_admin_who_answers(ready):
    _agent(ready, may=["remove_source"])
    held = _saved(ready, steps=[REMOVE])
    _run(ready, held["id"])
    [run] = _call(ready, "GET", f"{PATH}/{held['id']}/results", "op")["results"]
    approval = run["did"][0]["approval"]
    assert run["outcome"] == schedule_steps.WAITING
    assert [one["id"] for one in _call(ready, "GET", "/approvals", "op")["approvals"]] == [approval]
    for who in ("dana", "eve", "token"):
        _call(ready, "POST", f"/approvals/{approval}", who, {"approve": True}, 404)
    done = _call(ready, "POST", f"/approvals/{approval}", "op", {"approve": True})
    assert done["done"]
    assert _call(ready, "GET", f"/approvals/{approval}", "op")["decided_by"]


def test_sch_5_it_reaches_nothing_private_or_unticked(ready):
    context = ready["context"]
    refused = _call(ready, "PUT", AGENT, "op", {"knowledge_bases": [KB]}, 422)
    assert KB in refused["detail"]
    _agent(ready)
    who = workspace_agent.principal(context)
    with acting.as_person(context, who):
        rows = context.state.rows("SELECT id FROM artifacts WHERE source_id LIKE ?", (f"{KB}~%",))
        assert rows == []
        with pytest.raises(Exception, match="(?i)unknown|not found"):
            kb_scope.resolve(context, KB)


def test_sch_1_the_thirty_first_is_refused_with_many_saves_at_once(ready):
    _agent(ready)
    client, headers = ready["client"], ready["op"]
    bodies = [{**BODY, "task": f"Rest scratch {n}", "steps": [PAUSE]} for n in range(34)]

    def save(body: dict[str, Any]) -> int:
        card = client.post(PATH, json=body, headers=headers).json()["card"]
        again = {**body, "confirm": card["confirm"]}
        return client.post(PATH, json=again, headers=headers).status_code

    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(save, bodies))
    assert codes.count(200) == 30 and codes.count(409) == 4
    mine = _call(ready, "GET", PATH, "op")
    assert (mine["used"], mine["most"]) == (0, 15)


def test_no_admin_left_pauses_all_and_a_lost_key_gives_seven_days(ready):
    _agent(ready)
    context, held = ready["context"], _saved(ready)
    with workspace_scope.system(), workspace_scope.pool():
        lost = {"made_by": {"principal": "gone", "method": "personal_key", "token_id": "none"}}
        store.note_identity(context.state, held["id"], lost)
    now = datetime.now(UTC)

    def look(at: datetime) -> dict[str, Any]:
        with workspace_scope.system(), workspace_scope.pool():
            workspace_agent.look(context, at)
        return _call(ready, "GET", f"{PATH}/{held['id']}", "op")

    assert look(now)["state"] == "active"
    assert look(now + timedelta(days=6))["state"] == "active"
    ended = look(now + timedelta(days=8))
    assert ended["state"] == "paused" and "No Admin answers" in ended["why_paused"]
    change = {"version": ended["version"], "action": "resume"}
    again = _call(ready, "PUT", f"{PATH}/{held['id']}", "op", change)["schedule"]
    assert again["state"] == "active"
    _call(ready, "PUT", AGENT, "op", {"answer": False})
    assert _call(ready, "GET", f"{PATH}/{held['id']}", "op")["state"] == "paused"
