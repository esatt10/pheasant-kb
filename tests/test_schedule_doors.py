# ruff: noqa: F811
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.persistence import workspace_scope
from pheasant.services import agent_settings
from tests.test_agent_approvals import _fill, _mcp, notes  # noqa: F401
from tests.test_agent_runs_api import _send, offered  # noqa: F401
from tests.test_agent_sessions import _call, region, shared  # noqa: F401

pytestmark = pytest.mark.module_database
SAID = "Every day at 8, pause syncing scratch"
BODY = {"task": "Pause scratch", "rule": {"every": "day", "time": "08:00"}}
STEPS = [{"do": "pause_source", "source": "temp~scratch"}]


@pytest.fixture
def ready(notes: dict[str, Any], offered: Any) -> Any:
    context = notes["client"].app.state.services
    context.config.agents.schedules_enabled = True
    with workspace_scope.system():
        agent_settings.update(context, {"schedules_act": True}, "op")
    _fill(notes, 1)
    yield notes
    context.config.agents.schedules_enabled = False
    with workspace_scope.system():
        notes["state"].execute("DELETE FROM schedule_runs")
        notes["state"].execute("DELETE FROM schedules")


def _http(region: dict[str, Any], who: str, body: dict[str, Any], status: int = 200) -> Any:
    return _call(region, "POST", "/k/temp/schedules", who, body, status)


def _saved(region: dict[str, Any], who: str = "dana", **more: Any) -> dict[str, Any]:
    body = {**BODY, "steps": STEPS, **more}
    card = _http(region, who, body)["card"]
    return _http(region, who, {**body, "confirm": card["confirm"]})["schedule"]


def test_http_a_person_saves_steps_and_others_are_refused(ready):
    held = _saved(ready)
    assert held["steps"] == STEPS and held["state"] == "active"
    refused = _http(ready, "eve", {**BODY, "steps": STEPS}, 403)
    assert "sources.manage" in refused["detail"]
    assert ready["client"].post("/k/temp/schedules", json=BODY).status_code == 401
    _call(ready, "GET", f"/schedules/{held['id']}", "eve", status=404)


def test_mcp_an_agent_proposes_and_only_its_person_saves(ready):
    given = {"ask": "Every day at 8, pause scratch", "agent": "helper", "steps": STEPS}
    card = _mcp(ready, "dana", "create_schedule", given)["card"]
    made = _mcp(ready, "dana", "create_schedule", {**given, "confirm": card["confirm"]})
    held = made["schedule"]
    assert held["state"] == "proposed" and held["steps"] == STEPS
    key = ready["client"].post(
        "/auth/keys", json={"name": "script", "days": 1}, headers=ready["dana"]
    )
    ready["script"] = {"authorization": f"Bearer {key.json()['key']}"}
    approve = {"version": held["version"], "action": "approve"}
    path = f"/schedules/{held['id']}"
    assert _call(ready, "PUT", path, "script", approve, 403)["code"] == "PERSON_NEEDED"
    done = _call(ready, "PUT", f"/schedules/{held['id']}", "dana", approve)
    assert done["schedule"]["state"] == "active"
    assert "sources.manage" in _mcp(ready, "eve", "create_schedule", given)["error"]


def test_a2a_the_same_words_become_a_proposal(ready):
    held = _call(ready, "PUT", "/agent/address", "dana", {"enabled": True})
    reply = _send(ready, held["address"], "dana", SAID)
    assert reply.status_code == 200, reply.text
    assert "Proposed:" in reply.text and "/schedules" in reply.text
    [mine] = _call(ready, "GET", "/k/temp/schedules", "dana")["schedules"]
    assert mine["state"] == "proposed" and mine["steps"] == STEPS
    assert _send(ready, held["address"], "eve", SAID).status_code == 404
    assert _send(ready, held["address"], "nobody", SAID).status_code == 401
    _call(ready, "PUT", "/agent/address", "dana", {"enabled": False})


def test_the_app_shows_the_card_from_the_same_words(ready):
    say = {"text": SAID, "answer": False, "scope": "workspace"}
    [card] = [
        part
        for part in _call(ready, "POST", "/agent/talk", "dana", say)["parts"]
        if part["type"] == "card"
    ]
    assert card["card"]["steps"] == STEPS and "scratch" in card["card"]["does"][0]["says"]


def test_a_sync_time_goes_to_the_source_and_uses_no_schedule(ready):
    say = {"text": "sync scratch every 6 hours", "answer": False, "scope": "workspace"}
    [part] = [
        one
        for one in _call(ready, "POST", "/agent/talk", "dana", say)["parts"]
        if one["type"] == "action"
    ]
    assert part["action"]["do"] == "schedule_source" and part["action"]["hours"] == 6
    assert _call(ready, "GET", "/schedules", "dana")["schedules"] == []


def test_sch_1_twenty_saves_at_once_keep_to_fifteen_across_knowledge_bases(ready):
    bodies = [{**BODY, "task": f"Pause scratch {n}", "steps": STEPS} for n in range(20)]
    with ThreadPoolExecutor(8) as pool:
        cards = list(pool.map(lambda body: _http(ready, "dana", body)["card"], bodies))
        codes = list(
            pool.map(
                lambda pair: (
                    ready["client"]
                    .post(
                        "/k/temp/schedules",
                        json={**pair[0], "confirm": pair[1]["confirm"]},
                        headers=ready["dana"],
                    )
                    .status_code
                ),
                zip(bodies, cards, strict=True),
            )
        )
    assert sorted(codes) == [200] * 15 + [409] * 5
    listed = _call(ready, "GET", "/schedules", "dana")
    assert (listed["used"], listed["most"]) == (15, 15)
    full = _call(ready, "POST", "/schedules", "dana", BODY | {"task": "One more"})["card"]
    _call(
        ready,
        "POST",
        "/schedules",
        "dana",
        BODY | {"task": "One more", "confirm": full["confirm"]},
        409,
    )
    given = {"ask": "Every day at 8, tell me what changed", "agent": "helper"}
    card = _mcp(ready, "dana", "create_schedule", given)["card"]
    refused = _mcp(ready, "dana", "create_schedule", {**given, "confirm": card["confirm"]})
    assert "You use 15 of 15. Delete or merge one first." in refused["error"]
