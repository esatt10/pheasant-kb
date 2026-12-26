# ruff: noqa: F811
from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from typing import Any

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("pheasant_capture")

from pheasant_capture.ai_history.readers.exports.files import in_memory  # noqa: E402

from tests.test_ai_history import (  # noqa: E402
    SECRET,
    _system_reads,  # noqa: F401
    exchange,
    get,
    send,
    switch_on,
    visible,
)
from tests.test_private_visibility import region  # noqa: E402, F401

DAY = 86400.0
T0 = time.time() - 20 * DAY


def text(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat()


def chatgpt(talk: str, lines: list[tuple[str, str]], at: float = T0, **more: Any) -> dict[str, Any]:
    mapping: dict[str, Any] = {f"{talk}-r": {"id": f"{talk}-r", "parent": None, "children": []}}
    parent = f"{talk}-r"
    for n, (role, said) in enumerate(lines):
        node = f"{talk}-{n}"
        mapping[parent]["children"].append(node)
        mapping[node] = {
            "id": node,
            "parent": parent,
            "children": [],
            "message": {
                "id": node,
                "author": {"role": role},
                "create_time": at + n * 20,
                "content": {"content_type": "text", "parts": [said]},
                "metadata": {"model_slug": "g-9"},
                "recipient": "all",
            },
        }
        parent = node
    held = {"conversation_id": talk, "title": f"Talk {talk}", "create_time": at}
    return {**held, "mapping": mapping, "current_node": parent, **more}


def claude(talk: str, lines: list[tuple[str, str]], at: float = T0, **more: Any) -> dict[str, Any]:
    return {
        "uuid": talk,
        "name": f"Talk {talk}",
        "created_at": text(at),
        "updated_at": text(at),
        "account": {"uuid": "a"},
        "chat_messages": [
            {
                "uuid": f"{talk}-{n}",
                "sender": "human" if who == "user" else "assistant",
                "created_at": text(at + n * 20),
                "text": said,
                "content": [{"type": "text", "text": said}],
                "attachments": [],
                "files": [],
            }
            for n, (who, said) in enumerate(lines)
        ],
        **more,
    }


def upload(client, headers, files: dict[str, Any], **params: Any) -> Any:
    data = in_memory({k: json.dumps(v).encode() for k, v in files.items()})
    return client.post(
        "/ai-history/imports",
        params={"name": "export.zip", **params},
        content=data,
        headers=headers,
    )


def keep(client, headers, told: dict[str, Any]) -> dict[str, Any]:
    done = client.post(f"/ai-history/imports/{told['id']}/store", headers=headers)
    assert done.status_code == 200, done.text
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        held = next(i for i in get(client, headers, "/imports")["imports"] if i["id"] == told["id"])
        if held["state"] in ("stored", "failed"):
            assert held["state"] == "stored"
            return held
        time.sleep(0.2)
    raise AssertionError(held)


def test_a_chatgpt_export_is_shown_before_it_is_stored(region) -> None:
    client, dana, state = region["client"], region["dana"], region["state"]
    files = {
        "conversations.json": [
            chatgpt(
                "c1",
                [("user", f"Plan the zinc ferry {SECRET}"), ("assistant", "Try copper.")],
                gizmo_id="g-p-zinc",
                project_name="Zinc",
            ),
            chatgpt("c2", [("user", "Hello"), ("assistant", "Hi")], T0 + 500),
        ]
    }
    assert upload(client, dana, files).status_code == 409
    switch_on(client, dana, "codex")
    assert upload(client, dana, files).status_code in (400, 422)
    switch_on(client, dana, "chatgpt")
    tree = files["conversations.json"][0]["mapping"]
    tree["c1-0"]["children"].append("alt")
    tree["alt"] = {**tree["c1-1"], "id": "alt", "message": {**tree["c1-1"]["message"], "id": "alt"}}
    tree["alt"]["message"]["content"] = {"content_type": "text", "parts": ["Try lead."]}
    told = upload(client, dana, files).json()
    assert told["state"] == "preview" and told["counts"]["conversations"] == 2
    assert told["counts"]["new"] == 2 and told["counts"]["groups"] == 1
    assert told["counts"]["masked"] and told["counts"]["complete"] is False
    assert not state.rows("SELECT 1 AS x FROM ai_turns")
    held = state.rows("SELECT payload FROM ai_imports")[0]["payload"]
    import gzip

    assert SECRET not in gzip.decompress(bytes(held)).decode()
    assert keep(client, dana, told)["counts"]["stored"] == 5
    channel = get(client, dana, "/channels")["items"]
    assert {c["name"] for c in channel} == {"Zinc", "ChatGPT"}
    aside = state.rows("SELECT text FROM ai_turns WHERE aside=1")
    assert [r["text"] for r in aside] == ["Try lead."]
    again = upload(client, dana, files).json()
    assert again["state"] == "stored"
    visible(region)


def test_a_file_with_an_unknown_shape_is_held(region) -> None:
    client, dana, state = region["client"], region["dana"], region["state"]
    switch_on(client, dana, "chatgpt")
    talk = chatgpt("c1", [("user", "one"), ("assistant", "two")])
    keep(client, dana, upload(client, dana, {"conversations.json": [talk]}).json())
    before = [dict(r) for r in state.rows("SELECT turn_id FROM ai_turns ORDER BY 1")]
    odd = {**talk, **{f"new_{n}": 1 for n in range(4)}}
    told = upload(client, dana, {"conversations.json": [odd]}).json()
    assert told["state"] == "held" and "new_0" in told["counts"]["unknown_fields"]
    refused = client.post(f"/ai-history/imports/{told['id']}/store", headers=dana)
    assert refused.status_code in (400, 422)
    assert [dict(r) for r in state.rows("SELECT turn_id FROM ai_turns ORDER BY 1")] == before
    junk = client.post(
        "/ai-history/imports", params={"name": "a.json"}, content=b"{}", headers=dana
    )
    assert junk.status_code in (400, 422)


def test_the_same_session_live_and_in_an_export_is_one_conversation(region) -> None:
    client, dana, state = region["client"], region["dana"], region["state"]
    switch_on(client, dana, "codex", "chatgpt")
    live = []
    for n in range(1, 4):
        ask, reply = f"Question {n} on cedar", f"Cedar answer {n}"
        live += exchange("x1", n, ask, reply, T0 + n * 60, product="codex")
    send(client, dana, [e for e in live if "answer 2" not in str(e)])
    said = [
        (who, line)
        for n in range(1, 4)
        for who, line in (
            ("user", f"Question {n} on cedar"),
            ("assistant", f"Cedar answer {n}"),
        )
    ]
    other = [("user", "Question 1 on cedar"), ("assistant", "Different"), ("user", "More?")]
    files = {
        "conversations.json": [
            chatgpt("other-id", said, T0 + 60),
            chatgpt("unrelated", other, T0 + 9000),
        ]
    }
    told = upload(client, dana, files).json()
    assert told["counts"]["same_as_live"] == 1 and told["counts"]["new"] == 1
    keep(client, dana, told)
    talks = state.rows("SELECT * FROM ai_conversations ORDER BY started_at")
    assert len(talks) == 2 and json.loads(talks[0]["routes_json"]) == ["hooks", "export"]
    held = state.rows(
        "SELECT exchange, voice, text FROM ai_turns WHERE conversation_id=? ORDER BY exchange, at",
        (talks[0]["conversation_id"],),
    )
    assert [(int(r["exchange"]), r["text"]) for r in held] == [
        (n, line) for n in range(1, 4) for line in (f"Question {n} on cedar", f"Cedar answer {n}")
    ]
    client.delete("/ai-history", params={"conversation": talks[0]["conversation_id"]}, headers=dana)
    files["conversations.json"].append(chatgpt("new", [("user", "x"), ("assistant", "y")]))
    after = upload(client, dana, files).json()
    assert after["counts"]["forgotten"] == 1
    visible(region)


def test_a_claude_export_keeps_projects_and_leaves_shared_ones_out(region) -> None:
    client, dana, state = region["client"], region["dana"], region["state"]
    switch_on(client, dana, "claude")
    lines = [("user", "Which flour?"), ("assistant", "Rye.")]
    call = [
        {"type": "thinking", "thinking": "HIDDEN"},
        {"type": "tool_use", "id": "k", "name": "web_search", "input": {"query": "rye flour"}},
        {
            "type": "tool_result",
            "tool_use_id": "k",
            "content": [{"type": "text", "text": "OUTPUT"}],
        },
        {"type": "text", "text": "Rye."},
    ]
    first = claude("m1", lines, project_uuid="p1")
    first["chat_messages"][1]["content"] = call
    files = {
        "conversations.json": [first, claude("m2", lines, T0 + 99, project_uuid="p2")],
        "projects.json": [
            {"uuid": "p1", "name": "Bread", "prompt_template": "Use grams.", "is_private": True},
            {"uuid": "p2", "name": "Shared", "is_private": False},
        ],
        "users.json": [],
    }
    told = keep(client, dana, upload(client, dana, files).json())
    assert told["counts"]["conversations"] == 1
    rows = state.rows("SELECT text FROM ai_turns")
    assert {r["text"] for r in rows} == {"Which flour?", "Rye."}
    group = state.rows("SELECT * FROM ai_groups")[0]
    assert (group["name"], group["instructions"]) == ("Bread", "Use grams.")
    used = state.rows("SELECT * FROM ai_tool_calls")
    assert [(r["name"], r["target"]) for r in used] == [("web_search", "rye flour")]
    visible(region)


def test_a_newer_complete_export_holds_what_is_missing_and_a_partial_one_does_not(region) -> None:
    client, dana, state = region["client"], region["dana"], region["state"]
    switch_on(client, dana, "claude")
    talks = [
        claude(f"m{n}", [("user", f"ask {n}"), ("assistant", f"say {n}")], T0 + n * 100)
        for n in range(12)
    ]
    keep(client, dana, upload(client, dana, {"conversations.json": talks}).json())
    part = upload(client, dana, {"conversations.json": talks[:3]}).json()
    assert part["counts"]["complete"] is False and part["counts"]["missing"] == 0
    keep(client, dana, part)
    assert not state.rows("SELECT 1 AS x FROM ai_conversations WHERE held_until IS NOT NULL")
    more = [*talks[1:], claude("m99", [("user", "new"), ("assistant", "ok")], T0 + 5000)]
    whole = upload(client, dana, {"conversations.json": more}).json()
    assert whole["counts"]["complete"] is True and whole["counts"]["missing"] == 1
    keep(client, dana, whole)
    held = state.rows("SELECT native_id FROM ai_conversations WHERE held_until IS NOT NULL")
    assert [r["native_id"] for r in held] == ["m0"]
    visible(region)


def test_takeout_is_grouped_by_time_and_says_it_is_a_guess(region) -> None:
    client, dana = region["client"], region["dana"]
    switch_on(client, dana, "gemini")

    def entry(at: float, ask: str, said: str, **more: Any) -> dict[str, Any]:
        return {
            "header": "Gemini Apps",
            "title": f"Prompted {ask}",
            "time": text(at),
            "products": ["Gemini Apps"],
            "activityControls": ["Gemini Apps Activity"],
            "safeHtmlItem": [{"html": f"<p>{said} &amp; more</p><ul><li>one</li></ul>"}],
            **more,
        }

    held = [
        entry(T0, "sort the oak list", "Sorted"),
        entry(T0 + 600, "now by size", "Done"),
        entry(T0 + 9000, "a new thing", "Sure"),
        {"header": "Search", "title": "Searched for x", "time": text(T0), "products": ["Search"]},
    ]
    told = upload(client, dana, {"Takeout/My Activity/Gemini Apps/MyActivity.json": held}).json()
    assert told["counts"]["conversations"] == 2 and told["counts"]["guessed"] == 2
    keep(client, dana, told)
    sessions = get(client, dana, "/sessions")["items"]
    assert all(s["guessed"] for s in sessions) and len(sessions) == 2
    talk = get(client, dana, f"/conversations/{sessions[1]['conversation']['id']}")
    assert talk["guessed"] and [t["text"] for t in talk["turns"]][:2] == [
        "sort the oak list",
        "Sorted & more\none",
    ]
    visible(region)
