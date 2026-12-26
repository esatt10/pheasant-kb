# ruff: noqa: F811
from __future__ import annotations

import time
from typing import Any

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("pheasant_capture")

from tests.test_private_visibility import region  # noqa: E402, F401

T0 = time.time() - 3600.0
SECRET = "sk-proj-" + "a1B2c3D4e5F6g7H8" * 3


def hook(kind: str, session: str, turn: str, at: float, **more: Any) -> dict[str, Any]:
    product = more.pop("product", "claude-code")
    repo = more.pop("repo", {"name": "harbour", "root": "c:/work/harbour"})
    return {
        "history": True,
        "product": product,
        "at": at,
        "repo": repo,
        "hook": {
            "hook_event_name": kind,
            "session_id": session,
            "prompt_id" if product == "claude-code" else "turn_id": turn,
            "cwd": "C:\\work\\harbour",
            **more,
        },
    }


def exchange(
    session: str, n: int, ask: str, reply: str, at: float, **more: Any
) -> list[dict[str, Any]]:
    turn = f"{session}-p{n}"
    return [
        hook("UserPromptSubmit", session, turn, at, prompt=ask, **more),
        hook("Stop", session, turn, at + 20, last_assistant_message=reply, model="m-1", **more),
    ]


def send(client, headers, events: list[dict[str, Any]]) -> dict[str, Any]:
    answer = client.post("/trail/agent-events", json={"events": events}, headers=headers)
    assert answer.status_code == 200, answer.text
    return answer.json().get("history") or answer.json()


def switch_on(client, headers, *products: str, **more: Any) -> dict[str, Any]:
    answer = client.put(
        "/ai-history/settings",
        json={"products": {p: True for p in products or ("claude-code", "codex")}, **more},
        headers=headers,
    )
    assert answer.status_code == 200, answer.text
    return answer.json()


def get(client, headers, path: str, **params: Any) -> dict[str, Any]:
    answer = client.get(f"/ai-history{path}", params=params, headers=headers)
    assert answer.status_code == 200, answer.text
    return answer.json()


def visible(region: dict[str, Any], who: str = "dana") -> None:
    client = region["client"]
    source = get(client, region[who], "")["source"]
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        rows = region["state"].rows(
            "SELECT (SELECT COUNT(*) FROM ai_turns t JOIN ai_conversations c USING(conversation_id)"
            " WHERE t.source_id=? AND c.held_until IS NULL) AS turns,"
            " (SELECT COUNT(*) FROM artifacts WHERE source_id=?) AS docs,"
            " (SELECT COUNT(DISTINCT f.artifact_id) FROM chunks_fts f"
            " JOIN artifacts a ON a.id=f.artifact_id WHERE a.source_id=?) AS searchable",
            (source, source, source),
        )
        if rows and rows[0]["turns"] == rows[0]["docs"] == rows[0]["searchable"]:
            return
        time.sleep(0.3)
    raise AssertionError(f"not indexed: {dict(rows[0])}")


@pytest.fixture(autouse=True)
def _system_reads(region):
    from pheasant.persistence import workspace_scope

    with workspace_scope.system():
        yield


def test_everything_starts_off_and_a_switch_is_audited(region) -> None:
    client, dana = region["client"], region["dana"]
    first = get(client, dana, "")
    assert {p["state"] for p in first["products"]} == {"off"} and first["available"]
    told = send(client, dana, exchange("s1", 1, "hello there", "hi", T0))
    assert told["stored"] == 0 and told["dropped"] == {"product_off": 2}
    assert switch_on(client, dana)["changed"] == ["products"]
    audited = region["state"].rows(
        "SELECT COUNT(*) AS n FROM audit_events WHERE action='ai_history.settings_changed'"
    )
    assert int(audited[0]["n"]) == 1
    trail = client.put("/trail/settings", json={"threshold": 0.4}, headers=dana)
    assert trail.status_code == 200
    assert get(client, dana, "/settings")["products"]["codex"] is True


def test_turns_are_stored_once_masked_and_searchable_by_speaker(region) -> None:
    client, dana = region["client"], region["dana"]
    switch_on(client, dana)
    events = exchange(
        "s1", 1, f"Use zircon queues for the ferry. key {SECRET}", "Maybe try obsidian queues.", T0
    )
    events.insert(
        1,
        hook(
            "PostToolUse",
            "s1",
            "s1-p1",
            T0 + 5,
            tool_name="Edit",
            tool_use_id="u1",
            tool_input={
                "file_path": "C:\\work\\harbour\\src\\queue.py",
                "new_string": "SECRETBODY",
            },
            tool_response="done",
        ),
    )
    told = send(client, dana, events)
    assert (told["stored"], told["tools"]) == (2, 1), told
    assert told["masked"]
    again = send(client, dana, events)
    assert (again["stored"], again["duplicates"]) == (0, 2)
    held = region["state"].rows("SELECT * FROM ai_turns")
    assert not any(SECRET in str(dict(r)) for r in held)
    calls = region["state"].rows("SELECT * FROM ai_tool_calls")
    assert calls[0]["target"].endswith("queue.py") and "SECRETBODY" not in str(dict(calls[0]))
    visible(region)
    kb = get(client, dana, "")["knowledge_base"]
    found = client.post(
        "/search", json={"query": "zircon queues", "knowledge_base": kb}, headers=dana
    ).json()["results"]
    said = [h["attribution"] for h in found if h.get("attribution")]
    assert said and said[0]["voice"] == "you" and said[0]["label"].startswith("You said, in Claude")
    only = client.post(
        "/search",
        json={"query": "queues", "knowledge_base": kb, "voices": ["assistant"]},
        headers=dana,
    ).json()["results"]
    assert only and {h["attribution"]["voice"] for h in only if h.get("attribution")} == {
        "assistant"
    }
    chunks = region["state"].rows("SELECT artifact_id, COUNT(*) n FROM chunks GROUP BY artifact_id")
    voices = region["state"].rows(
        "SELECT artifact_id, COUNT(DISTINCT voice) n FROM ai_turns GROUP BY artifact_id"
    )
    assert chunks and all(int(r["n"]) == 1 for r in voices)


def test_the_views_page_without_repeating_or_skipping(region) -> None:
    client, dana = region["client"], region["dana"]
    switch_on(client, dana)
    events = []
    for s in range(3):
        for n in range(4):
            events += exchange(f"s{s}", n, f"ask {s} {n}", f"reply {s} {n}", T0 + 600 * s)
    send(client, dana, events)
    seen, cursor = [], None
    while True:
        page = get(client, dana, "/timeline", limit=5, **({"cursor": cursor} if cursor else {}))
        seen += [e["id"] for e in page["items"]]
        cursor = page["next"]
        if not cursor:
            break
    turns = [i for i in seen if i.startswith("tn_")]
    assert len(seen) == len(set(seen)) and len(turns) == 24
    channels = get(client, dana, "/channels")["items"]
    assert [c["name"] for c in channels] == ["harbour"]
    assert channels[0]["conversations"] == 3 and channels[0]["exchanges"] == 12
    sessions = get(client, dana, "/sessions", channel="harbour")
    assert sessions["count"] == 3 and not any(s["guessed"] for s in sessions["items"])
    only = get(client, dana, "/timeline", voice="you", conversation="ask 1 0")
    assert only["count"] == 4 and {e["voice"] for e in only["items"]} == {"you"}


def test_your_name_wins_and_edits_can_be_undone(region) -> None:
    client, dana, state = region["client"], region["dana"], region["state"]
    switch_on(client, dana)
    send(client, dana, exchange("s1", 1, "start the ferry work", "ok", T0))
    channel = get(client, dana, "/channels")["items"][0]
    before = state.rows("SELECT MAX(seq) AS s, COUNT(*) AS n FROM ai_turns")[0]
    path = f"/ai-history/channels/{channel['id']}"
    body = {"action": "rename", "revision": channel["revision"], "name": "Ferry"}
    done = client.patch(path, json=body, headers=dana)
    assert done.status_code == 200, done.text
    assert dict(state.rows("SELECT MAX(seq) AS s, COUNT(*) AS n FROM ai_turns")[0]) == dict(before)
    stale = client.patch(path, json={**body, "name": "Other"}, headers=dana)
    assert stale.status_code == 409 and stale.json()["current"]["name"] == "Ferry"
    send(
        client,
        dana,
        exchange(
            "s1", 2, "more", "ok 2", T0 + 60, repo={"name": "harbour-2", "root": "c:/work/harbour"}
        ),
    )
    held = get(client, dana, "/channels")["items"][0]
    assert held["name"] == "Ferry" and "harbour-2" in held["also_known_as"]
    assert get(client, dana, "/channels", channel="harbour-2")["count"] == 1
    line = get(client, dana, "/timeline")["items"]
    renamed = [e for e in line if e["kind"] == "change" and e["can_undo"]]
    assert renamed[0]["made_by"] == "You" and renamed[0]["after"]["name"] == "Ferry"
    undone = client.post(f"/ai-history/changes/{done.json()['change']}/undo", headers=dana)
    assert undone.status_code == 409, "the channel changed since, so undo names it"


def test_join_split_and_move_with_undo(region) -> None:
    client, dana = region["client"], region["dana"]
    switch_on(client, dana)
    send(client, dana, exchange("s1", 1, "one", "ok", T0))
    other = {"name": "harbour", "remote": "github.com/me/harbour"}
    send(client, dana, exchange("c1", 1, "two", "ok", T0 + 60, product="codex", repo=other))
    channels = get(client, dana, "/channels")["items"]
    assert len(channels) == 2
    joined = client.patch(
        f"/ai-history/channels/{channels[0]['id']}",
        json={"action": "join", "revision": channels[0]["revision"], "into": channels[1]["id"]},
        headers=dana,
    )
    assert joined.status_code == 200, joined.text
    one = get(client, dana, "/channels")["items"]
    assert len(one) == 1 and {g["product"] for g in one[0]["groups"]} == {"claude-code", "codex"}
    undone = client.post(f"/ai-history/changes/{joined.json()['change']}/undo", headers=dana)
    assert undone.status_code == 200, undone.text
    assert len(get(client, dana, "/channels")["items"]) == 2
    talk = get(client, dana, "/sessions", product="codex")["items"][0]["conversation"]["id"]
    held = get(client, dana, f"/conversations/{talk}")
    target = next(
        c for c in get(client, dana, "/channels")["items"] if c["id"] != held["channel"]["id"]
    )
    moved = client.patch(
        f"/ai-history/conversations/{talk}",
        json={"action": "move", "revision": held["revision"], "channel": target["id"]},
        headers=dana,
    )
    assert moved.status_code == 200, moved.text
    assert get(client, dana, f"/conversations/{talk}")["channel"]["id"] == target["id"]


def test_forgetting_leaves_nothing_and_it_does_not_come_back(region) -> None:
    client, dana, state = region["client"], region["dana"], region["state"]
    switch_on(client, dana)
    gone = exchange("s1", 1, "the quartz password plan", "quartz it is", T0)
    send(client, dana, gone + exchange("s2", 1, "the basalt plan", "basalt", T0 + 60))
    visible(region)
    talk = get(client, dana, "/sessions", conversation="the quartz password plan")
    talk_id = talk["items"][0]["conversation"]["id"]
    none = client.delete("/ai-history", headers=dana)
    assert none.status_code in (400, 422)
    kept = client.delete(
        "/ai-history", params={"conversation": talk_id, "preview": True}, headers=dana
    ).json()
    assert kept["would_remove"]["exchanges"] == 1
    done = client.delete("/ai-history", params={"conversation": talk_id}, headers=dana)
    assert done.status_code == 200, done.text
    assert done.json()["removed"]["turns"] == 2
    visible(region)
    for table in ("ai_turns", "ai_changes", "ai_conversations", "chunks", "chunks_fts"):
        held = " ".join(str(dict(r)) for r in state.rows(f"SELECT * FROM {table}"))
        assert "quartz" not in held, table
    assert send(client, dana, gone)["stored"] == 0
    assert "quartz" not in str(get(client, dana, "/changes"))
    kb = get(client, dana, "")["knowledge_base"]
    found = client.post("/search", json={"query": "quartz", "knowledge_base": kb}, headers=dana)
    assert "quartz" not in found.text.replace('"query":"quartz"', "")


def test_a_deleted_conversation_is_held_then_restored(region) -> None:
    client, dana = region["client"], region["dana"]
    switch_on(client, dana)
    send(client, dana, exchange("s1", 1, "the marble plan", "ok", T0))
    visible(region)
    send(client, dana, [hook("ConversationGone", "s1", "", T0 + 90, reason="deleted")])
    visible(region)
    assert not [e for e in get(client, dana, "/timeline")["items"] if e["kind"] == "turn"]
    send(client, dana, exchange("s1", 2, "back to marble", "ok", T0 + 120))
    visible(region)
    assert len(get(client, dana, "/timeline", voice="you")["items"]) == 2


def test_nobody_else_sees_any_of_it(region) -> None:
    client, dana, state = region["client"], region["dana"], region["state"]
    settings = switch_on(client, dana)
    assert settings["products"]["claude-code"]
    send(client, dana, exchange("s1", 1, "the cobalt plan", "cobalt", T0))
    visible(region)
    kb = get(client, dana, "")["knowledge_base"]
    talk = get(client, dana, "/sessions")["items"][0]["conversation"]["id"]
    for who in ("eve", "op", "token"):
        headers = region[who]
        assert get(client, headers, "/timeline")["items"] == []
        assert get(client, headers, "/channels")["items"] == []
        assert get(client, headers, "/changes")["changes"] == []
        missing = client.get(f"/ai-history/conversations/{talk}", headers=headers)
        assert missing.status_code == 404
        searched = client.post(
            "/search", json={"query": "cobalt plan", "knowledge_base": kb}, headers=headers
        )
        assert searched.status_code == 404 or not searched.json()["results"]
    from pheasant.persistence import workspace_scope

    with workspace_scope.as_principal("eve@example.com"):
        for table in ("ai_turns", "ai_conversations", "ai_channels", "ai_changes", "ai_refs"):
            assert not state.rows(f"SELECT * FROM {table}"), table


def test_the_brief_keeps_to_its_order_and_budget(region) -> None:
    client, dana = region["client"], region["dana"]
    switch_on(client, dana)
    repo = {
        "name": "harbour",
        "root": "c:/work/harbour",
        "instructions": "Always write tests first.",
        "instructions_name": "CLAUDE.md",
    }
    events = exchange(
        "s1", 1, "Let's go with Postgres for the ferry.", "I'd suggest adding Redis.", T0, repo=repo
    )
    events += exchange("s1", 2, "Don't use Redis at all.", "Understood.", T0 + 60, repo=repo)
    send(client, dana, events)
    body = {"repository": "harbour", "max_tokens": 1500}
    got = client.post("/ai-history/context", json=body, headers=dana)
    assert got.status_code == 200, got.text
    out = got.json()
    sections = {s["title"]: s["items"] for s in out["brief"]["sections"]}
    assert list(sections) == [
        "Standing instructions",
        "You decided",
        "You ruled out",
        "Still open",
        "Suggested, unconfirmed",
        "Topics",
        "Touched",
        "Newest per product",
    ]
    assert "Postgres" in sections["You decided"][0]["text"]
    assert "Redis" in sections["You ruled out"][0]["text"]
    assert sections["Suggested, unconfirmed"][0]["voice"] == "assistant"
    assert out["tokens"] <= 1500
    plain = client.post("/ai-history/context", json={**body, "brief": False}, headers=dana).json()
    assert "brief" not in plain and plain["exchanges"]
