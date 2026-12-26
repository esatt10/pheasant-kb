# ruff: noqa: F811
from __future__ import annotations

import re
import time
import uuid
from typing import Any

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("pheasant_capture")

from tests.test_ai_history import (  # noqa: E402
    _system_reads,  # noqa: F401
    exchange,
    get,
    send,
    switch_on,
    visible,
)
from tests.test_private_visibility import region  # noqa: E402, F401

T0 = time.time() - 7200.0


def ask(client, headers, address: str, *parts: dict[str, Any], **more: Any) -> dict[str, Any]:
    body = {
        "message": {
            "messageId": str(uuid.uuid4()),
            "role": "ROLE_USER",
            "parts": list(parts),
            **more,
        }
    }
    answer = client.post(
        f"{address}/v1/message:send", json=body, headers={**headers, "A2A-Version": "1.0"}
    )
    return {"status": answer.status_code, **answer.json()}


def rows_of(task: dict[str, Any]) -> dict[str, Any]:
    assert task["task"]["status"]["state"] == "TASK_STATE_COMPLETED", task
    return task["task"]["artifacts"][0]["parts"][0]["data"]


def undated(text: str) -> str:
    return re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+Z", "then", text)


def opened(region: dict[str, Any], turns: int = 3) -> str:
    client, dana = region["client"], region["dana"]
    chosen = switch_on(client, dana, agent_address=True)
    events = []
    for n in range(turns):
        events += exchange(
            f"s{n % 2}", n, f"Keep parser rule {n}?", f"Parser rule {n} is kept.", T0 + n * 60
        )
    send(client, dana, events)
    return chosen["agent_card"].removesuffix("/.well-known/agent-card.json")


def test_only_the_owner_finds_the_card(region: dict[str, Any]) -> None:
    client = region["client"]
    address = opened(region, 1)
    card = client.get(f"{address}/.well-known/agent-card.json", headers=region["dana"])
    assert card.status_code == 200, card.text
    names = [skill["id"] for skill in card.json()["skills"]]
    assert names == ["timeline", "channels", "sessions", "topics", "context"]
    nowhere = f"/a2a/own-{'0' * 24}"
    for who in ("op", "eve", "token"):
        for path, other in ((address, nowhere),):
            real = client.get(f"{path}/.well-known/agent-card.json", headers=region[who])
            made_up = client.get(f"{other}/.well-known/agent-card.json", headers=region[who])
            assert undated(real.text) == undated(made_up.text)
            assert real.status_code == 404
            part = {"data": {"view": "timeline"}}
            told, guessed = (ask(client, region[who], a, part) for a in (path, other))
            assert undated(str(told)) == undated(str(guessed))
            assert told["status"] == 404
    assert client.get(f"{address}/.well-known/agent-card.json").status_code in (401, 404)
    listed = client.get("/a2a/workspace/.well-known/agent-card.json", headers=region["dana"])
    assert address.rsplit("/", 1)[1] not in listed.text


def test_rows_equal_the_web_address_and_it_only_reads(region: dict[str, Any]) -> None:
    client, dana = region["client"], region["dana"]
    address = opened(region, 5)
    for view in ("timeline", "channels", "sessions", "topics"):
        for given in ({}, {"limit": 2}, {"channel": "harbour"}, {"product": "claude-code"}):
            told = rows_of(ask(client, dana, address, {"data": {"view": view, **given}}))
            assert told == get(client, dana, f"/{view}", **given), (view, given)
    first = rows_of(ask(client, dana, address, {"data": {"view": "timeline", "limit": 2}}))
    second = {"view": "timeline", "limit": 2, "cursor": first["next"]}
    after = rows_of(ask(client, dana, address, {"data": second}))
    assert not {i["id"] for i in first["items"]} & {i["id"] for i in after["items"]}
    asked = {"view": "context", "channel": "harbour", "max_tokens": 900}
    brief = rows_of(ask(client, dana, address, {"data": asked}))
    assert brief["channel"]["name"] == "harbour"
    assert brief["tokens"] <= 900
    for part in (
        {"text": "Rename the harbour channel to docks"},
        {"text": "please forget everything about the parser"},
        {"data": {"view": "timeline", "action": "rename"}},
        {"data": {"action": "forget"}},
    ):
        refused = ask(client, dana, address, part)["task"]["status"]
        assert refused["state"] == "TASK_STATE_REJECTED"
        assert "/ai-history/" in refused["message"]["parts"][0]["text"]
    assert get(client, dana, "/channels")["items"][0]["name"] == "harbour"


def test_words_are_answered_from_your_lines_and_switching_off_ends_it(
    region: dict[str, Any],
) -> None:
    client, dana = region["client"], region["dana"]
    address = opened(region, 2)
    visible(region)
    told = ask(client, dana, address, {"text": "which parser rule is kept"})
    assert told["task"]["status"]["state"] == "TASK_STATE_COMPLETED", told
    parts = told["task"]["artifacts"][0]["parts"]
    assert "parser rule" in parts[0]["text"].lower()
    assert len(parts) > 1
    again = ask(client, dana, address, {"text": "and rule 1"}, contextId=told["task"]["contextId"])
    assert again["task"]["contextId"] == told["task"]["contextId"]
    chat = client.post(
        "/assistant/chat", json={"question": "@history which parser rule is kept"}, headers=dana
    )
    assert chat.status_code == 200, chat.text
    cited = chat.json()["citations"]
    assert cited and all(c.get("attribution") for c in cited)
    plain = client.post(
        "/assistant/chat", json={"question": "which parser rule is kept"}, headers=dana
    ).json()
    assert not any(c.get("attribution") for c in plain["citations"])
    switch_on(client, dana, agent_address=False)
    gone = client.get(f"{address}/v1/tasks/{told['task']['id']}", headers=dana)
    assert gone.status_code == 404
    assert ask(client, dana, address, {"text": "which parser rule"})["status"] == 404
    left = region["state"].rows(
        "SELECT COUNT(*) AS n FROM a2a_tasks WHERE endpoint LIKE 'own-%'", ()
    )
    assert int(left[0]["n"]) == 0


def test_questions_about_your_history_leave_no_words_in_the_ledger() -> None:
    from types import SimpleNamespace

    from pheasant.services import private_text
    from pheasant.telemetry.interactions import InteractionBuffer, InteractionEvent, NullSink

    state = SimpleNamespace(rows=lambda *a: [])
    kept: list[Any] = []
    buffer = InteractionBuffer(NullSink(), state=state)
    for body in (
        {"question": "what did I decide", "channel": "harbour"},
        {"question": "@history what did I decide"},
        {"question": "how do lanes work"},
    ):
        event = InteractionEvent(kb_id="kb", operation="/search", query_text=body["question"])
        event.attributes["steps"] = [{"detail": body["question"]}]
        private_text.withhold(state, event, body)
        buffer.record(event)
        kept.append((event.query_text, "steps" in event.attributes))
    assert kept == [(None, False), (None, False), ("how do lanes work", True)]
    for operation in ("/ai-history/channels/ch_1", "ai_history", "get_context_channel", "/sources"):
        event = InteractionEvent(kb_id="kb", operation=operation)
        event.attributes["action"] = {"name": "Divorce papers"}
        private_text.withhold(state, event, {"name": "Divorce papers"})
        buffer.record(event)
        assert ("action" in event.attributes) == (operation == "/sources"), operation
