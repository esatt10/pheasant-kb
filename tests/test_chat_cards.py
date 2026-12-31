from __future__ import annotations

import json
import urllib.parse
from typing import Any

import pytest

pytest.importorskip("pheasant_workplace")

from pheasant_workplace import cards, conversation, slack, store, teams  # noqa: E402

from pheasant.services import agent_ready  # noqa: E402
from tests.test_workplace import (  # noqa: E402, F401
    _drive,
    _event,
    _posted,
    _signed,
    answers,
    inline,
    region,
    slack_api,
)

BASE = "https://kb.example.com"
TABLE = "| Day | Time |\n|---|---|\n| Mon | 05:30 |\n| Tue | 06:00 |"
CODE = "```yaml\nfoo: 1\nbar:\n  - 2\n```"
ITEM = {
    "id": "p1",
    "version": 1,
    "digest": "ab" * 32,
    "title": "Refund FAQ says 14 days",
    "summary": "The policy now says 30.",
    "why": "You wrote it",
    "edits": [{"sentence": "s1", "before": "14 days", "text": "30 days"}],
    "text": None,
    "destination": None,
    "sources": [{"path": "policy.md"}],
}
FINDING = {
    "id": "f1",
    "version": 2,
    "text": "Totals round in the ledger",
    "agent": "codex",
    "written_by": None,
    "evidence": [{"path": "billing.md"}],
}


def _parts() -> list[dict[str, Any]]:
    return [
        {"type": "text", "text": "One thing is ready.", "tone": "plain"},
        {"type": "facts", "title": "Right now", "rows": [{"label": "Running", "value": "0"}]},
        {"type": "item", "item": ITEM, "code": agent_ready.code_of(ITEM), "usable": True},
        {
            "type": "finding",
            "finding": FINDING,
            "code": agent_ready.finding_code(FINDING),
            "can_review": True,
        },
        {
            "type": "answer",
            "answer": {"answer": f"See [1].\n\n{TABLE}\n\n{CODE}", "citations": []},
        },
        {"type": "choices", "options": [{"label": "My tasks", "say": "Show my tasks"}]},
        {"type": "link", "label": "See all", "to": "/watches?view=ready"},
    ]


def test_slack_gets_native_tables_code_and_buttons_within_its_limits():
    blocks = cards.slack(_parts(), BASE)
    said = [block["text"] for block in blocks if block["type"] == "markdown"]
    assert any(TABLE in text and CODE in text for text in said)
    assert any("Now: 14 days" in text and "New: 30 days" in text for text in said)
    buttons = [one for block in blocks if block["type"] == "actions" for one in block["elements"]]
    code = agent_ready.code_of(ITEM)
    assert [one["text"]["text"] for one in buttons] == [
        *("Use this change", "Not useful", "Change it first", "Confirm", "My tasks", "See all")
    ]
    assert buttons[0]["value"] == f"use {code}" and buttons[0]["style"] == "primary"
    assert buttons[2]["url"] == f"{BASE}/watches?item=p1"
    assert len({one["action_id"] for one in buttons}) == len(buttons)

    long = [{"type": "text", "text": "x" * 9_000, "tone": "plain"}] * 60
    many = cards.slack(long, BASE)
    assert len(many) <= 50
    assert sum(len(block["text"]) for block in many) <= 12_000


def test_teams_gets_a_card_with_a_real_table_and_buttons():
    card = cards.teams(_parts(), BASE)
    assert (card["type"], card["version"]) == ("AdaptiveCard", "1.5")
    shown = [item for box in card["body"] for item in box["items"]]
    [table] = [item for item in shown if item["type"] == "Table"]
    cells = [[cell["items"][0]["text"] for cell in row["cells"]] for row in table["rows"]]
    assert cells == [["Day", "Time"], ["Mon", "05:30"], ["Tue", "06:00"]]
    [code] = [item for item in shown if item.get("fontType") == "Monospace"]
    assert "foo: 1" in code["text"] and "```" not in json.dumps(card)
    actions = [action for item in shown for action in item.get("actions", [])]
    assert actions[0]["data"] == {cards.SAY: f"use {agent_ready.code_of(ITEM)}"}
    assert {"type": "Action.OpenUrl", "title": "See all", "url": f"{BASE}/watches?view=ready"} in (
        actions
    )


def test_without_a_public_address_no_button_points_nowhere():
    told = json.dumps([cards.slack(_parts(), ""), cards.teams(_parts(), "")])
    assert "/watches" not in told and "Not useful" in told


def test_a_change_opened_from_chat_reaches_the_agent_in_ask():
    for said in ("Pause handbook", "@agent Pause handbook"):
        part = {"type": "action", "title": "Pause", "said": said}
        [button] = cards.buttons(part, "https://kb.example.com")
        assert button["url"] == "https://kb.example.com/?say=%40agent%20Pause%20handbook"


def test_a_plain_message_stays_plain_and_a_table_gets_the_layout():
    assert teams._message("Paused.")["text"] == "Paused."
    assert teams._message(TABLE)["attachments"][0]["contentType"] == cards.CARD_TYPE
    assert not cards.needs_layout("a | b") and cards.needs_layout(CODE)


def test_when_slack_refuses_the_layout_the_words_still_arrive(slack_api, monkeypatch):  # noqa: F811
    sent: list[dict[str, Any]] = []

    def refuse(method: str, data: dict[str, Any], token: str, timeout: float = 15.0) -> Any:
        sent.append(dict(data))
        if "blocks" in data:
            return {"ok": False, "error": "invalid_blocks"}
        return {"ok": True, "ts": "9"}

    monkeypatch.setattr(slack, "_post", refuse)
    outlet = slack.Outlet("D1", "1.0", "U1")
    assert outlet.post("Ready.", _parts(), BASE) == "9"
    assert ["blocks" in one for one in sent] == [True, False] and sent[-1]["text"] == "Ready."


def _link(services: Any) -> None:
    store.put_link(
        services,
        store.Link(
            "slack", "T1", "U1", "local", {"roles": ["Admin"]}, "Pat", "local", store.now_iso()
        ),
    )


def _click(value: str, *, at: str = "1.1", channel: str = "D1") -> tuple[bytes, dict[str, str]]:
    payload = {
        "type": "block_actions",
        "user": {"id": "U1"},
        "team": {"id": "T1"},
        "channel": {"id": channel},
        "message": {"ts": "50.0", "thread_ts": "49.0"},
        "actions": [{"action_id": f"{cards.SAY}:0", "value": value, "action_ts": at}],
    }
    import hashlib
    import hmac

    from tests.test_workplace import SECRET

    body = urllib.parse.urlencode({"payload": json.dumps(payload)}).encode()
    headers = _signed({})[1]
    stamp = headers["x-slack-request-timestamp"]
    digest = hmac.new(SECRET.encode(), f"v0:{stamp}:".encode() + body, hashlib.sha256)
    return body, {
        **headers,
        "x-slack-signature": f"v0={digest.hexdigest()}",
        "content-type": "application/x-www-form-urlencoded",
    }


def test_the_agent_talks_in_a_direct_message_and_not_in_a_channel(
    region,  # noqa: F811
    slack_api,  # noqa: F811
    inline,  # noqa: F811
    answers,  # noqa: F811
):
    config, tools = region
    _link(tools.services)
    from pheasant_workplace import service

    service.bind_channel(tools.services, "slack", "C1", sources=[])

    async def steps(client: Any) -> None:
        for number, (text, im) in enumerate((("status", True), ("ready", False), ("why?", False))):
            channel = "D1" if im else "C1"
            event = _event(text, event_id=f"A{number}", im=im, channel=channel)
            body, headers = _signed(event)
            await client.post("/workplace/slack/events", content=body, headers=headers)

    _drive(config, steps)
    sent = [data for name, data in slack_api if name == "chat.postMessage"]
    blocks = json.loads(sent[0]["blocks"])
    assert "section" in {block["type"] for block in blocks}
    assert _posted(slack_api)[1] == conversation.ONLY_YOU
    assert [one.question for one in answers] == ["why?"]


def test_a_click_is_checked_done_once_and_answered_in_its_thread(
    region,  # noqa: F811
    slack_api,  # noqa: F811
    inline,  # noqa: F811
):
    config, tools = region
    _link(tools.services)

    async def steps(client: Any) -> list[int]:
        body, headers = _click("Show my tasks")
        forged = {**headers, "x-slack-signature": "v0=00"}
        codes = []
        for sent in (forged, headers, headers):
            found = await client.post("/workplace/slack/actions", content=body, headers=sent)
            codes.append(found.status_code)
        junk = _signed({"a": 1})
        found = await client.post("/workplace/slack/actions", content=junk[0], headers=junk[1])
        return [*codes, found.status_code]

    assert _drive(config, steps) == [401, 200, 200, 400]
    sent = [data for name, data in slack_api if name == "chat.postMessage"]
    assert len(sent) == 1 and "switched off" in sent[0]["text"]
    assert (sent[0]["channel"], sent[0]["thread_ts"]) == ("D1", "49.0")


def test_a_link_button_or_another_apps_button_does_nothing():
    base = {"type": "block_actions", "user": {"id": "U1"}, "channel": {"id": "D1"}}
    for action in ({"action_id": f"{cards.SAY}:2"}, {"action_id": "other", "value": "use x"}):
        assert slack.clicked({**base, "actions": [action]}) is None


def test_a_teams_button_arrives_as_its_words():
    activity = {
        "type": "message",
        "value": {cards.SAY: "Show my tasks"},
        "from": {"id": "29:1", "aadObjectId": "a1"},
        "conversation": {"id": "c1", "conversationType": "personal"},
        "serviceUrl": "https://smba.trafficmanager.net/amer/",
        "id": "m1",
        "recipient": {"id": "28:bot"},
        "channelData": {"tenant": {"id": "t1"}},
    }
    assert teams.incoming(activity)["text"] == "Show my tasks"
    assert teams.incoming({**activity, "text": "hello", "value": None})["text"] == "hello"


def _buttons(sent: dict[str, Any]) -> dict[str, str]:
    return {
        one["text"]["text"]: one.get("value") or one.get("url", "")
        for block in json.loads(sent.get("blocks") or "[]")
        if block["type"] == "actions"
        for one in block["elements"]
    }


def test_a_change_is_pressed_in_chat_by_its_person_and_a_delete_only_in_pheasant(
    region,  # noqa: F811
    slack_api,  # noqa: F811
    inline,  # noqa: F811
):
    config, tools = region
    _link(tools.services)

    async def says(client: Any, text: str, number: int) -> dict[str, str]:
        body, headers = _signed(_event(text, event_id=f"P{number}", im=True, channel="D1"))
        await client.post("/workplace/slack/events", content=body, headers=headers)
        return _buttons([data for name, data in slack_api if name == "chat.postMessage"][-1])

    async def steps(client: Any) -> list[dict[str, str]]:
        made = await says(client, "Create a knowledge base called Made in chat", 1)
        for _ in range(2):
            body, headers = _click(made["Create"])
            await client.post("/workplace/slack/actions", content=body, headers=headers)
        gone = await says(client, "Remove the knowledge base Made in chat", 2)
        return [made, gone]

    made, gone = _drive(config, steps)
    assert made["No thanks"].startswith("decline ap-")
    bases = tools.services.state.rows("SELECT kb_id FROM knowledge_base_lifecycle")
    assert "made-in-chat" in {str(row["kb_id"]) for row in bases}
    assert not [value for value in gone.values() if value.startswith("approve")], gone
    waiting = tools.services.state.rows(
        "SELECT id, level FROM agent_approvals WHERE state='waiting'"
    )
    assert [int(row["level"]) for row in waiting] == [5]

    async def typed(client: Any) -> None:
        await says(client, f"approve {waiting[0]['id']}", 3)

    _drive(config, typed)
    left = tools.services.state.rows(
        "SELECT state FROM agent_approvals WHERE id=?", (waiting[0]["id"],)
    )
    assert left[0]["state"] == "waiting" and "signed-in" in _posted(slack_api)[-1]
