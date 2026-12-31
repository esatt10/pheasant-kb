# ruff: noqa: F811
from __future__ import annotations

import json
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.mcp_server.profiles import MY_TOOLS
from tests.test_action_sets import CALM, OPEN, PAGE, _listed, _save, sets  # noqa: F401
from tests.test_agent_doors import _result, _rpc, _tool
from tests.test_agent_runs_api import _send
from tests.test_agent_sessions import _call, region, shared  # noqa: F401
from tests.test_step_lists import _paused, lists  # noqa: F401

pytestmark = pytest.mark.module_database
VALUES = {"source": "support"}


@pytest.fixture
def doors(sets: dict[str, Any]) -> Any:
    config = sets["client"].app.state.services.config
    rules, a2a = config.agents, config.server.a2a
    before = rules.own_agent_tools, rules.own_agent_addresses, a2a.enabled
    rules.own_agent_tools = rules.own_agent_addresses = a2a.enabled = True
    yield sets
    rules.own_agent_tools, rules.own_agent_addresses, a2a.enabled = before


def _approve(region: dict[str, Any], approval: str) -> None:
    _call(region, "POST", f"/approvals/{approval}", "dana", {"approve": True})


def _all_of(run: dict[str, Any]) -> list[str]:
    [part] = [one for one in run["parts"] if one["type"] == "action"]
    return [one["state"] for one in part["steps"]]


def test_mcp_1_one_tool_does_everything_with_sets_within_the_size_limit(doors):
    for path in ("/mcp/me", "/mcp/all"):
        tools = _result(_rpc(doors, "dana", "tools/list", path))["tools"]
        assert [one["name"] for one in tools].count("action_sets") == 1
    mine = _result(_rpc(doors, "dana", "tools/list"))["tools"]
    assert {one["name"] for one in mine} == {*MY_TOOLS, "action_sets"} and len(mine) <= 6
    assert len(json.dumps(mine).encode()) <= 8_192
    held = _tool(doors, "dana", "action_sets", action="save", fields=dict(CALM))
    assert held["origin"] == "mine"
    changed = _tool(
        doors,
        "dana",
        "action_sets",
        action="edit",
        set=held["id"],
        fields={"version": 1, "about": "Hm"},
    )
    assert changed["version"] == 2
    assert _tool(doors, "dana", "action_sets", action="read", set="calm-it-down")["about"] == "Hm"
    assert (
        _tool(doors, "dana", "action_sets", action="put_away", set="calm-it-down")["state"]
        == "away"
    )
    assert _tool(doors, "dana", "action_sets", action="bring_back", set="calm-it-down")["id"]
    shared = _tool(
        doors, "dana", "action_sets", action="share", set="calm-it-down", knowledge_base="temp"
    )
    assert shared["shared_with"] == "temp" and "Calm it down" in _listed(doors, "eve")


def test_mcp_1_a_run_waits_until_its_last_step_is_settled(doors):
    _save(doors)
    told = _tool(
        doors,
        "dana",
        "action_sets",
        action="run",
        set="Calm it down",
        values=VALUES,
        knowledge_base="temp",
    )
    assert told["state"] == "waiting" and told["link"].endswith(told["approval"])
    assert doors["model"].asked == [] and not _paused(doors, "support")
    assert "Pause syncing support" in told["text"] and "Waits for step 1" in told["text"]
    assert all("code" not in one or one["code"] is None for one in told["parts"])
    _approve(doors, told["approval"])
    after = _tool(doors, "dana", "action_sets", action="run", run=told["id"])
    assert after["state"] == "done" and set(_all_of(after)) == {"done"}
    assert _paused(doors, "support")


def test_mcp_1_each_set_is_a_prompt_that_never_presses(doors):
    _save(doors)
    for who, found in (("dana", True), ("eve", False)):
        prompts = _result(_rpc(doors, who, "prompts/list"))["prompts"]
        named = {one["name"]: one for one in prompts}
        assert ("set-calm-it-down" in named) is found, who
    [asked] = named_arguments(doors)
    assert asked["name"] == "source" and asked["required"]
    got = _result(
        _rpc(doors, "dana", "prompts/get", name="set-calm-it-down", arguments={"source": "support"})
    )
    said = got["messages"][0]["content"]["text"]
    assert "action=run" in said and '"support"' in said and "do not press" in said


def named_arguments(doors: dict[str, Any]) -> list[dict[str, Any]]:
    prompts = _result(_rpc(doors, "dana", "prompts/list"))["prompts"]
    return next(one for one in prompts if one["name"] == "set-calm-it-down")["arguments"]


def _card(doors: dict[str, Any], address: str, who: str = "dana") -> dict[str, Any]:
    path = f"{address}/.well-known/agent-card.json"
    return _call(doors, "GET", path, who)


def test_a2a_1_a_chosen_set_is_a_skill_on_the_private_card_and_runs_as_a_task(doors):
    held = _save(doors)
    address = _call(doors, "PUT", "/agent/address", "dana", {"enabled": True})["address"]
    assert [one["id"] for one in _card(doors, address)["skills"]] == ["ask", "command"]
    _call(doors, "PUT", f"/agent/sets/{held['id']}", "dana", {"on_card": True})
    skills = {one["id"]: one for one in _card(doors, address)["skills"]}
    assert "Run Calm it down" in skills["set:calm-it-down"]["description"]
    data = {"set": "calm-it-down", "values": VALUES, "knowledge_base": "temp"}
    sent = _send(doors, address, "dana", "", parts=[{"data": data}])
    assert sent.status_code == 200, sent.text
    task = sent.json()["task"]
    assert "INPUT_REQUIRED" in task["status"]["state"]
    assert "/agent?approval=" in sent.text and not _paused(doors, "support")
    assert _send(doors, address, "eve", "Run Calm it down").status_code in (401, 403, 404)
    assert _send(doors, address, "nobody", "Run Calm it down").status_code == 401


def test_a2a_1_the_page_reaches_the_agent_over_its_address(doors):
    address = _call(doors, "PUT", "/agent/address", "dana", {"enabled": True})["address"]
    data = {"text": "Pause this", "page": {**PAGE, "open": OPEN}}
    sent = _send(doors, address, "dana", "", parts=[{"data": data}])
    assert "Pause syncing handbook" in sent.text and doors["model"].asked == []


@pytest.mark.parametrize("who", ("dana", "eve"))
def test_perm_1_every_way_in_gives_the_same_steps_and_the_same_refusal(doors, who):
    held = _save(doors)
    _call(doors, "POST", f"/agent/sets/{held['id']}/share", "dana", {"knowledge_base": "temp"})
    body = {"set": held["id"], "values": VALUES, "knowledge_base": "temp"}
    said = {
        "run": _call(doors, "POST", f"/agent/sets/{held['id']}/run", who, body)["text"],
        "talk": _talk(doors, who, held["id"]),
        "mcp": _tool(doors, who, "action_sets", action="run", **body)["text"],
    }
    started = _call(doors, "POST", "/agent/runs", who, body | {"scope": "workspace"})
    ended = _call(doors, "GET", f"/agent/runs/{started['id']}?wait=20", who)
    said["runs"] = ended["text"]
    for door, text in said.items():
        assert ("Pause syncing support" in text) is (who == "dana"), (door, text)
        assert ("Contributor" in text) is (who == "eve"), (door, text)
    assert not _paused(doors, "support")


def _talk(doors: dict[str, Any], who: str, set_id: str) -> str:
    body = {"set": set_id, "values": VALUES, "page": PAGE}
    return _call(doors, "POST", "/agent/talk", who, body)["text"]


def test_perm_1_signed_out_is_refused_at_every_door(doors):
    held = _save(doors)
    assert _rpc(doors, "nobody", "tools/call", name="action_sets").status_code == 401
    assert _rpc(doors, "nobody", "prompts/list").status_code == 401
    for path in ("/agent/runs", "/agent/talk", f"/agent/sets/{held['id']}/run"):
        _call(doors, "POST", path, "nobody", {"set": held["id"]}, 401)


def test_a2a_1_the_exact_command_runs_a_set_and_hands_back_its_link(doors):
    _save(doors)
    where = {"action": "run", "set": "calm-it-down", "values": VALUES, "knowledge_base": "temp"}
    address = _call(doors, "PUT", "/agent/address", "dana", {"enabled": True})["address"]
    data = {"command": "action_sets", "arguments": where}
    message = {"messageId": "m-1", "role": "ROLE_USER", "parts": [{"data": data}]}
    headers = {**doors["dana"], "A2A-Version": "1.0"}
    reply = doors["client"].post(
        f"{address}/v1/message:send", json={"message": message}, headers=headers
    )
    status = reply.json()["task"]["status"]
    assert status["state"] == "TASK_STATE_INPUT_REQUIRED", status
    assert "approval=" in status["message"]["parts"][0]["text"]
    assert not _paused(doors, "support")
