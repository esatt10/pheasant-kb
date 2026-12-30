# ruff: noqa: F811
from __future__ import annotations

import threading
import time
import uuid
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant import cancel_scope
from pheasant.services import agent_talk
from tests.test_agent_approvals import _mcp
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
def offered(region: dict[str, Any]) -> Any:
    rules = region["client"].app.state.services.config.agents
    a2a = region["client"].app.state.services.config.server.a2a
    before = (rules.own_agent_addresses, a2a.enabled)
    rules.own_agent_addresses, a2a.enabled = True, True
    yield region
    rules.own_agent_addresses, a2a.enabled = before


def _start(region: dict[str, Any], *replies: Any, text: str = ASK, who: str = "dana") -> Any:
    region["model"].replies, region["model"].asked = list(replies), []
    started = _call(region, "POST", "/agent/runs", who, {"text": text})
    return _call(region, "GET", f"/agent/runs/{started['id']}?wait=30", who)


def _send(region: dict[str, Any], address: str, who: str, text: str, **more: Any) -> Any:
    message = {
        "messageId": str(uuid.uuid4()),
        "role": "ROLE_USER",
        "parts": [{"text": text}],
        **more,
    }
    return region["client"].post(
        f"{address}/v1/message:send",
        json={"message": message},
        headers={**region.get(who, {}), "A2A-Version": "1.0"},
    )


def test_api_1_a_run_waits_for_a_person_and_ends_after_the_press(region):
    told = _start(region, LOOK, _adds(*region["search"].urls))
    assert told["state"] == "waiting" and told["link"].endswith(told["approval"])
    assert _addresses(region) == set()
    for who, status in (("eve", 404), ("op", 404)):
        _call(region, "GET", f"/agent/runs/{told['id']}", who, status=status)
    assert region["client"].get(f"/agent/runs/{told['id']}").status_code == 401
    yes = {"approve": True}
    done = _call(region, "POST", f"/approvals/{told['approval']}", "dana", yes)
    ended = _call(region, "GET", f"/agent/runs/{told['id']}", "dana")
    assert ended["state"] == "done" and ended["receipt"] == done["step"]
    assert _addresses(region) == set(region["search"].urls)


def test_api_1_a_run_is_stopped_before_its_next_step_and_resumed(region, monkeypatch):
    real, going = agent_talk.reply, threading.Event()

    def slow(*args: Any, **kwargs: Any) -> Any:
        going.set()
        for _ in range(200):
            time.sleep(0.05)
            cancel_scope.check()
        return real(*args, **kwargs)

    monkeypatch.setattr(agent_talk, "reply", slow)
    run = _call(region, "POST", "/agent/runs", "dana", {"text": "What is Temp?"})["id"]
    assert going.wait(10)
    _call(region, "POST", f"/agent/runs/{run}/stop", "eve", status=404)
    assert _call(region, "POST", f"/agent/runs/{run}/stop", "dana")["state"] == "stopped"
    again = _call(region, "POST", f"/agent/runs/{run}/stop", "dana", status=409)
    assert again["code"] == "RUN_SETTLED"
    monkeypatch.setattr(agent_talk, "reply", real)
    region["model"].replies = [{"kind": "question"}]
    _call(region, "POST", f"/agent/runs/{run}/resume", "dana")
    assert _call(region, "GET", f"/agent/runs/{run}?wait=30", "dana")["state"] == "done"


def test_mcp_the_same_ask_gives_a_link_and_adds_nothing(region):
    region["model"].replies = [LOOK, _adds(*region["search"].urls)]
    said = {"text": ASK, "scope": "workspace"}
    told = _mcp(region, "dana", "talk_to_agent", said)
    assert "/agent?approval=" in str(told) and _addresses(region) == set()
    region["model"].replies = [LOOK, _adds(*region["search"].urls)]
    assert "/agent?approval=" not in str(_mcp(region, "eve", "talk_to_agent", said))


def test_a2a_1_only_the_owner_finds_the_address(offered):
    region = offered
    assert _call(region, "GET", "/agent/address", "dana")["enabled"] is False
    held = _call(region, "PUT", "/agent/address", "dana", {"enabled": True})
    card = _call(region, "GET", held["card"], "dana")
    assert [skill["id"] for skill in card["skills"]] == ["ask", "command"]
    for who in ("eve", "op", "token"):
        _call(region, "GET", held["card"], who, status=404)
        assert _send(region, held["address"], who, ASK).status_code == 404
    assert _send(region, held["address"], "nobody", ASK).status_code == 401
    _call(region, "PUT", "/agent/address", "dana", {"enabled": False})
    _call(region, "GET", held["card"], "dana", status=404)


def test_a2a_the_same_ask_needs_the_owners_press(offered):
    region = offered
    held = _call(region, "PUT", "/agent/address", "dana", {"enabled": True})
    region["model"].replies = [LOOK, _adds(*region["search"].urls)]
    reply = _send(region, held["address"], "dana", ASK)
    assert reply.status_code == 200, reply.text
    status = reply.json()["task"]["status"]
    assert status["state"] == "TASK_STATE_INPUT_REQUIRED", status
    text = status["message"]["parts"][0]["text"]
    assert "/agent?approval=" in text and _addresses(region) == set()
    approval = text.split("approval=", 1)[1].split()[0]
    _call(region, "POST", f"/approvals/{approval}", "dana", {"approve": True})
    assert _addresses(region) == set(region["search"].urls)
