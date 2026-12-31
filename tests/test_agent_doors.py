# ruff: noqa: F811
from __future__ import annotations

import json
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.mcp_server.profiles import MY_TOOLS
from tests.test_agent_runs_api import _send, _start, offered  # noqa: F401
from tests.test_agent_sessions import (  # noqa: F401
    ASK,
    LOOK,
    _addresses,
    _adds,
    _call,
    region,
    shared,
)

pytestmark = pytest.mark.module_database


@pytest.fixture
def doors(offered: dict[str, Any]) -> Any:
    rules = offered["client"].app.state.services.config.agents
    before, rules.own_agent_tools = rules.own_agent_tools, True
    yield offered
    rules.own_agent_tools = before


def _rpc(held: dict[str, Any], who: str, method: str, path: str = "/mcp/me", **params: Any) -> Any:
    return held["client"].post(
        path,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        headers={**held.get(who, {}), "accept": "application/json, text/event-stream"},
    )


def _result(reply: Any) -> dict[str, Any]:
    assert reply.status_code == 200, reply.text
    text = reply.text
    if "data:" in text:
        text = next(line[5:].strip() for line in text.splitlines() if line.startswith("data:"))
    return json.loads(text)["result"]


def _tool(held: dict[str, Any], who: str, tool: str, **given: Any) -> dict[str, Any]:
    result = _result(_rpc(held, who, "tools/call", name=tool, arguments=given))
    text = result["content"][0]["text"]
    return {"error": text} if result.get("isError") else json.loads(text)


def test_mcp_1_my_agent_has_few_small_tools_and_is_off_until_an_admin_turns_it_on(doors):
    tools = _result(_rpc(doors, "dana", "tools/list"))["tools"]
    assert {tool["name"] for tool in tools} == {*MY_TOOLS, "action_sets"} and len(tools) <= 6
    assert len(json.dumps(tools).encode()) <= 8_192
    everything = _result(_rpc(doors, "dana", "tools/list", "/mcp/all"))["tools"]
    assert not {tool["name"] for tool in everything} & set(MY_TOOLS)
    assert _call(doors, "GET", "/agent/address", "dana")["mcp"] == "/mcp/me"
    assert _rpc(doors, "nobody", "tools/list").status_code == 401
    doors["client"].app.state.services.config.agents.own_agent_tools = False
    assert _rpc(doors, "dana", "tools/list").status_code == 404
    assert "me" not in {one["name"] for one in _call(doors, "GET", "/mcp/info", "dana")["profiles"]}
    assert _call(doors, "GET", "/agent/address", "dana")["mcp"] is None


def test_mcp_2_my_agent_waits_with_a_link_and_ends_after_the_press(doors):
    doors["model"].replies = [LOOK, _adds(*doors["search"].urls)]
    told = _tool(doors, "dana", "ask_my_agent", text=ASK)
    assert told["state"] == "waiting" and told["link"].endswith(told["approval"])
    assert _addresses(doors) == set()
    [waits] = _tool(doors, "dana", "list_my_approvals")["approvals"]
    assert waits["id"] == told["approval"]
    assert _tool(doors, "dana", "list_my_approvals", id=waits["id"])["can_press"] is False
    assert "error" in _tool(doors, "eve", "follow_my_agent", run=told["id"])
    assert _tool(doors, "eve", "list_my_approvals")["approvals"] == []
    _call(doors, "POST", f"/approvals/{told['approval']}", "dana", {"approve": True})
    ended = _tool(doors, "dana", "follow_my_agent", run=told["id"])
    assert ended["state"] == "done" and ended["receipt"]
    assert f"until a person confirms this: {told['link']}" in told["text"].splitlines()[-1]
    assert _addresses(doors) == set(doors["search"].urls)
    assert told["id"] in {one["id"] for one in _tool(doors, "dana", "follow_my_agent")["runs"]}
    assert "error" in _tool(doors, "dana", "stop_my_agent", run=told["id"])


def test_my_agent_tells_what_it_can_do_by_area_and_by_word(doors):
    areas = _tool(doors, "eve", "list_my_agent_actions")["areas"]
    assert "add_sources" in areas["Sources"]
    found = _tool(doors, "eve", "list_my_agent_actions", about="move source")["actions"]
    assert {one["name"] for one in found} == {"move_source"}
    assert found[0]["example"] and found[0]["allowed"] is False


def _over(doors: dict[str, Any], door: str, who: str) -> tuple[str, str]:
    plan = [LOOK, _adds(*doors["search"].urls)]
    doors["model"].replies, doors["model"].asked = list(plan), []
    if door == "talk":
        body = {"text": ASK, "answer": False, "scope": "workspace"}
        told = _call(doors, "POST", "/agent/talk", who, body)
        return told["session"], told["text"]
    if door == "runs":
        told = _start(doors, *plan, who=who)
        return told["session"], told["text"]
    if door == "mcp":
        told = _tool(doors, who, "ask_my_agent", text=ASK)
        return told["session"], told["text"]
    held = _call(doors, "PUT", "/agent/address", who, {"enabled": True})
    before = {one["id"] for one in _call(doors, "GET", "/agent/sessions", who)["sessions"]}
    sent = _send(doors, held["address"], who, ASK)
    assert sent.status_code == 200, sent.text
    after = _call(doors, "GET", "/agent/sessions", who)["sessions"]
    [session] = [one["id"] for one in after if one["id"] not in before]
    return session, sent.text


def test_the_same_ask_gives_the_same_steps_card_and_refusal_through_every_door(doors):
    seen, refused = {}, {}
    for door in ("talk", "runs", "mcp", "a2a"):
        for who, kept in (("dana", seen), ("eve", refused)):
            session, text = _over(doors, door, who)
            steps = _call(doors, "GET", f"/agent/sessions/{session}", who)["steps"]
            kept[door] = [(one["kind"], one["action"], one["state"]) for one in steps]
            says = "Contributor" in text or "right" in text.lower() or "sources.manage" in text
            assert says is (who == "eve") or who == "dana", (door, text)
    assert len({str(one) for one in seen.values()}) == 1, seen
    assert len({str(one) for one in refused.values()}) == 1, refused
    assert _addresses(doors) == set()
    for door in ("/agent/talk", "/agent/runs"):
        _call(doors, "POST", door, "nobody", {"text": ASK}, 401)
    assert _rpc(doors, "nobody", "tools/call", name="ask_my_agent").status_code == 401
    address = _call(doors, "PUT", "/agent/address", "dana", {"enabled": True})["address"]
    assert _send(doors, address, "nobody", ASK).status_code == 401
