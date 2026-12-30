# ruff: noqa: F811
from __future__ import annotations

import json
import uuid
from typing import Any

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("mcp")

from pheasant.extensions import ChatAction, Extension
from pheasant.persistence import workspace_scope
from pheasant.services import agent_actions, agent_commands, agent_parity
from tests.test_agent_approvals import _fill, _held, notes  # noqa: F401
from tests.test_agent_runs_api import offered  # noqa: F401
from tests.test_agent_sessions import _call, region, shared  # noqa: F401

pytestmark = pytest.mark.module_database
INPUT, DONE, REJECTED = (f"TASK_STATE_{one}" for one in ("INPUT_REQUIRED", "COMPLETED", "REJECTED"))


@pytest.fixture
def held(offered: dict[str, Any], notes: dict[str, Any]) -> dict[str, Any]:
    return {**notes, "addresses": {}}


def _address(held: dict[str, Any], who: str) -> str:
    if who not in held["addresses"]:
        told = _call(held, "PUT", "/agent/address", who, {"enabled": True})
        held["addresses"][who] = told["address"]
    return held["addresses"][who]


def _ask(held: dict[str, Any], who: str, address: str | None = None, **data: Any) -> Any:
    message = {
        "messageId": str(uuid.uuid4()),
        "role": "ROLE_USER",
        "parts": [{"data": data, "mediaType": "application/json"}],
    }
    reply = held["client"].post(
        f"{address or _address(held, who)}/v1/message:send",
        json={"message": message},
        headers={**held[who], "A2A-Version": "1.0"},
    )
    assert reply.status_code == 200, reply.text
    return reply.json()["task"]


def _run(held: dict[str, Any], who: str, command: str, **given: Any) -> dict[str, Any]:
    task = _ask(held, who, command=command, arguments=given)
    assert task["status"]["state"] == DONE, task["status"]
    return task["artifacts"][0]["parts"][1]["data"]["result"]


def _waits(held: dict[str, Any], who: str, command: str, **given: Any) -> str:
    status = _ask(held, who, command=command, arguments=given)["status"]
    assert status["state"] == INPUT, status
    return status["message"]["parts"][0]["text"].split("approval=", 1)[1].split()[0]


def _refused(held: dict[str, Any], who: str, **data: Any) -> str:
    status = _ask(held, who, **data)["status"]
    assert status["state"] == REJECTED, status
    return status["message"]["parts"][0]["text"]


def _listed(held: dict[str, Any], who: str, about: Any = True) -> dict[str, Any]:
    task = _ask(held, who, commands=about)
    found = task["artifacts"][0]["parts"][1]["data"]["commands"]
    return {one["name"]: one for one in found}


def test_a_caller_sees_only_the_commands_they_may_run(held):
    mine, readers = _listed(held, "dana"), _listed(held, "eve")
    assert {"add_source", "search_context", "remove_source"} <= set(mine)
    assert "search_context" in readers and "add_source" not in readers
    assert not {"connect_service", "start_service_sign_in"} & set(mine)
    one = _listed(held, "dana", "add-source")["add_source"]
    assert "target" in one["input"]["properties"] and "principal" not in str(one["input"])
    assert "remove_source" in _listed(held, "dana", "remove source")
    assert "Contributor" in _refused(held, "eve", command="add_source") or "no command" in _refused(
        held, "eve", command="add_source"
    )


def test_a_change_you_can_undo_runs_at_once_and_is_yours(held):
    _fill(held, 1)
    told = _run(held, "dana", "list_documents", knowledge_base="temp")
    assert "note-000.md" in json.dumps(told)
    made = _run(held, "dana", "create_knowledge_base", name="From afar")
    assert made["knowledge_base"]["id"] == "from-afar"
    with workspace_scope.system():
        [row] = held["state"].rows(
            "SELECT via FROM audit_events WHERE entity_id='from-afar' "
            "ORDER BY created_at DESC LIMIT 1"
        )
    assert row["via"] == "a2a"
    said = _refused(held, "dana", command="list_documents", arguments={})
    assert "knowledge_base" in said
    task = _ask(held, "dana", command="list_documents", knowledge_base="temp")
    assert task["status"]["state"] == DONE


def test_a_delete_waits_even_where_tools_may_delete_at_once(held):
    _fill(held, 2)
    rules = held["client"].app.state.services.config.agents
    before, rules.tools_delete_at_once = rules.tools_delete_at_once, True
    try:
        given = {"knowledge_base": "temp", "documents": ["note-000.md"]}
        approval = _waits(held, "dana", "archive_documents", **given)
        source = {"knowledge_base": "temp", "source_name": "temp~scratch"}
        _waits(held, "dana", "remove_source", **source)
        _waits(held, "dana", "manage_knowledge_base", action="remove", knowledge_base="temp")
        _waits(held, "dana", "delete_sync_pipeline", what="pipeline", **source)
        assert "signed" in _refused(
            held,
            "dana",
            command="manage_knowledge_base",
            arguments={"action": "remove_now", "knowledge_base": "temp", "confirm": "temp"},
        )
    finally:
        rules.tools_delete_at_once = before
    assert len(_held(held)) == 2
    task = _ask(held, "dana", approval=approval)
    assert task["artifacts"][0]["parts"][1]["data"]["approval"]["state"] == "waiting"
    _call(held, "POST", f"/approvals/{approval}", "eve", {"approve": True}, 404)
    _call(held, "POST", f"/approvals/{approval}", "dana", {"approve": True})
    assert _held(held) == {"note-001.md"}


def test_reaching_other_people_waits_and_runs_as_you_after_the_press(held):
    def members() -> str:
        told = _run(held, "dana", "manage_knowledge_base", action="members", knowledge_base="temp")
        return json.dumps(told)

    who = "ann@example.com"
    given = {"action": "add_member", "knowledge_base": "temp", "member": who}
    approval = _waits(held, "dana", "manage_knowledge_base", **given)
    assert who not in members()
    card = _call(held, "GET", f"/approvals/{approval}", "dana")
    assert card["can_press"] and card["level"] == agent_actions.DELETE
    assert {"label": "member", "value": who} in card["rows"]
    done = _call(held, "POST", f"/approvals/{approval}", "dana", {"approve": True})
    assert done["done"] and who in members()
    _call(held, "POST", f"/approvals/{approval}", "dana", {"approve": True}, 409)


def test_what_cannot_be_run_says_why(held):
    secret = _refused(held, "dana", command="connect_service", arguments={"secret": "hush-1"})
    assert "types it in the app" in secret and "hush-1" not in secret
    assert "search_context" in _refused(held, "dana", command="serch_context")
    assert "does not take colour" in _refused(
        held, "dana", command="list_sources", arguments={"colour": "red"}
    )
    assert "object" in _refused(held, "dana", command="list_sources", arguments=["temp"])


def test_a_published_knowledge_base_runs_no_command(held):
    from pheasant.services import a2a_publish

    services = held["client"].app.state.services
    with workspace_scope.system():
        a2a_publish.publish(services, "temp")
    task = _ask(
        held,
        "dana",
        address="/a2a/temp",
        command="create_knowledge_base",
        arguments={"name": "Not made"},
    )
    assert "command" not in json.dumps(task.get("artifacts") or [])
    bases = _run(held, "dana", "list_knowledge_bases")
    assert "not-made" not in json.dumps(bases)


def test_an_added_command_that_costs_money_waits(monkeypatch):
    added = Extension(
        id="notes",
        api_version=1,
        mcp_permissions={"dig": "sources.manage", "tidy": "sources.manage"},
        chat_actions=tuple(
            ChatAction(name, "Do it.", (), "", dict, dict, str, level=3, cost=cost, covers=(name,))
            for name, cost in (("dig", "The research"), ("tidy", ""))
        ),
    )
    monkeypatch.setattr(agent_commands, "installed_extensions", lambda: (added,))
    monkeypatch.setattr("pheasant.services.agent_built_in.installed_extensions", lambda: (added,))
    tool = {"reads": False, "removes": False, "schema": {"properties": {}}}
    assert agent_commands.waits({**tool, "name": "dig"}, {})
    assert not agent_commands.waits({**tool, "name": "tidy"}, {})
    assert agent_commands.waits({**tool, "name": "unheard_of"}, {})


def test_every_change_that_deletes_reaches_or_spends_waits(held):
    tools = {one["name"]: one for one in held["client"].app.state.services.commands.listed()}
    with workspace_scope.system():
        assert len(tools) > 150
    actions = agent_actions.every().values()
    high = {
        name: action.level
        for action in actions
        for name in action.covers
        if action.level >= agent_actions.REACH and name in tools
    }
    special = {
        *agent_commands.VERBS,
        *agent_commands.OWN_CARD,
        *agent_commands.ONLY_LOOKS_WHEN_BARE,
        "record_artifact",
    }
    kept = agent_parity.stays()
    at_once = [
        name
        for name, tool in tools.items()
        if (name in high or tool["removes"])
        and name not in special
        and not agent_commands.waits(tool, {})
    ]
    assert at_once == []
    for name in agent_commands.ONLY_LOOKS_WHEN_BARE & set(tools):
        assert agent_commands.waits(tools[name], {"mode": "auto"})
    for name in agent_commands.VERBS.keys() & set(tools):
        assert agent_commands.waits(tools[name], {"action": "something_new"}), name
    assert agent_commands.waits(tools["record_artifact"], {"scope": "org"})
    assert agent_commands.waits(tools["delete_artifact"], {"artifact_id": "mem-1"})
    for name, why in kept.items():
        if why == agent_parity.OPERATOR and name in tools and name not in special:
            assert agent_commands.waits(tools[name], {}), name
