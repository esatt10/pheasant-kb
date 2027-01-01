from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pheasant.a2a import protocol as p
from pheasant.a2a import signing
from pheasant.persistence import a2a_store
from pheasant.services import a2a_publish, a2a_tasks, assistant
from tests.a2a_region import (
    CONFIGURED,
    MEMBERS,
    PRIVATE,
    SHARED,
    UNPUBLISHED,
    ask,
    auth,
    build,
    frames,
    message,
    rpc,
    wait_for,
)

pytestmark = pytest.mark.module_database

QUESTION = "When does the zeppelin launch window open?"
CARD_FIELDS = {
    "name": str,
    "description": str,
    "supportedInterfaces": list,
    "version": str,
    "capabilities": dict,
    "defaultInputModes": list,
    "defaultOutputModes": list,
    "skills": list,
}


@pytest.fixture(scope="module")
def region(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    patch = pytest.MonkeyPatch()
    found = build(tmp_path_factory.mktemp("a2a"), patch)
    for kb in (CONFIGURED, SHARED, MEMBERS):
        a2a_publish.publish(found["services"], kb)
    yield found
    patch.undo()


def card(region: dict[str, Any], agent: str, **headers: str) -> dict[str, Any]:
    answer = region["client"].get(f"/a2a/{agent}/.well-known/agent-card.json", headers=headers)
    assert answer.status_code == 200, answer.text
    return answer.json()


def check_card(found: dict[str, Any]) -> None:
    for name, kind in CARD_FIELDS.items():
        assert isinstance(found.get(name), kind) and found[name], name
    for item in found["supportedInterfaces"]:
        assert set(item) >= {"url", "protocolBinding", "protocolVersion"}
        assert item["url"].startswith("http")
        assert item["protocolBinding"] in ("JSONRPC", "HTTP+JSON")
    for skill in found["skills"]:
        assert all(skill.get(name) for name in ("id", "name", "description", "tags"))
    assert found["capabilities"]["streaming"] and found["capabilities"]["pushNotifications"]
    for requirement in found.get("securityRequirements") or []:
        assert set(requirement["schemes"]) <= set(found["securitySchemes"])


def test_a_published_knowledge_base_serves_a_valid_card(region) -> None:
    found = card(region, SHARED)
    check_card(found)
    first = found["supportedInterfaces"][0]
    assert first["url"].endswith(f"/a2a/{SHARED}") and first["protocolVersion"] == "1.0"
    again = region["client"].get(f"/a2a/{SHARED}/.well-known/agent-card.json")
    assert "max-age" in again.headers["cache-control"]
    unchanged = region["client"].get(
        f"/a2a/{SHARED}/.well-known/agent-card.json",
        headers={"If-None-Match": again.headers["etag"]},
    )
    assert unchanged.status_code == 304


def test_the_workspace_card_lists_what_its_reader_may_ask(region) -> None:
    public = region["client"].get("/.well-known/agent-card.json").json()
    check_card(public)
    assert {skill["id"] for skill in public["skills"]} == {CONFIGURED, SHARED}
    dana = region["client"].get("/.well-known/agent-card.json", headers=auth("dana")).json()
    assert {skill["id"] for skill in dana["skills"]} == {CONFIGURED, SHARED, MEMBERS}
    bo = region["client"].get("/.well-known/agent-card.json", headers=auth("bo")).json()
    assert {skill["id"] for skill in bo["skills"]} == {CONFIGURED, SHARED}


def test_an_unpublished_and_an_unknown_agent_look_the_same(region) -> None:
    answers = []
    for agent in (UNPUBLISHED, PRIVATE, MEMBERS, "no-such-agent"):
        for headers in ({}, auth("bo")):
            found = region["client"].get(
                f"/a2a/{agent}/.well-known/agent-card.json", headers=headers
            )
            body = found.json()
            body["error"]["details"][0]["metadata"].pop("timestamp", None)
            answers.append((found.status_code, json.dumps(body, sort_keys=True)))
    assert len(set(answers)) == 1 and answers[0][0] == 404


def test_a_call_without_a_token_is_refused_and_the_card_is_not(region) -> None:
    client = region["client"]
    assert client.get(f"/a2a/{SHARED}/.well-known/agent-card.json").status_code == 200
    body = {"jsonrpc": "2.0", "id": 1, "method": "GetTask", "params": {"id": "x"}}
    assert client.post(f"/a2a/{SHARED}", json=body).status_code == 401
    assert client.get(f"/a2a/{SHARED}/v1/tasks").status_code == 401


def test_a_completed_task_cites_what_the_ask_pane_cites(region) -> None:
    task = ask(region, SHARED, QUESTION)["result"]["task"]
    assert task["status"]["state"] == p.COMPLETED
    text, *cited = task["artifacts"][0]["parts"]
    pane = (
        region["client"]
        .post(f"/k/{SHARED}/assistant/chat", json={"question": QUESTION}, headers=auth("ana", None))
        .json()
    )
    assert text["text"] == pane["answer"]
    assert task["artifacts"][0]["metadata"]["timings"]["stages"]
    shown = [c for c in pane["citations"] if c.get("used")] or pane["citations"]
    assert [part["data"]["index"] for part in cited] == [c["index"] for c in shown]
    assert [part["data"]["title"] for part in cited] == [c["title"] for c in shown]
    first = cited[0]["data"]
    assert first["source"] == "notes" and first["locator"]["path"] == "launch.md"
    assert first["synced_at"].startswith("20") and first["knowledge_base"] == SHARED


def _normal(task: dict[str, Any]) -> dict[str, Any]:
    parts = task["artifacts"][0]["parts"]
    return {"state": task["status"]["state"], "parts": parts}


def test_both_bindings_give_the_same_answer_over_forty_questions(region) -> None:
    subjects = ("zeppelin launch", "mooring drill", "launch window", "crew rehearsal", "March")
    shapes = (
        "When is the {}?",
        "Who does the {}?",
        "What do the notes say about the {}?",
        "How often is the {}?",
        "Is the {} on the ninth?",
        "Tell me about the {}",
        "Where is the {}?",
        "Why does the {} matter?",
    )
    questions = [shape.format(subject) for subject in subjects for shape in shapes]
    assert len(questions) == 40
    for question in questions:
        one = ask(region, SHARED, question)["result"]["task"]
        two = region["client"].post(
            f"/a2a/{SHARED}/v1/message:send",
            json={"message": message(question)},
            headers=auth("ana"),
        )
        assert two.headers["content-type"].startswith("application/a2a+json")
        assert _normal(one) == _normal(two.json()["task"]), question


def test_get_list_and_cancel_agree_across_bindings(region) -> None:
    client, headers = region["client"], auth("cy")
    made = ask(region, SHARED, QUESTION, who="cy")["result"]["task"]
    over_rpc = rpc(region, SHARED, "GetTask", {"id": made["id"]}, who="cy")["result"]
    over_rest = client.get(f"/a2a/{SHARED}/v1/tasks/{made['id']}", headers=headers).json()
    assert over_rpc == over_rest == made
    short = rpc(region, SHARED, "GetTask", {"id": made["id"], "historyLength": 0}, who="cy")
    assert "history" not in short["result"]
    ask(region, SHARED, "Who rehearses?", who="cy")
    one = rpc(region, SHARED, "ListTasks", {"pageSize": 1}, who="cy")["result"]
    two = client.get(f"/a2a/{SHARED}/v1/tasks?pageSize=1", headers=headers).json()
    assert one == two and one["totalSize"] == 2 and one["nextPageToken"]
    assert "artifacts" not in one["tasks"][0]
    rest = rpc(
        region, SHARED, "ListTasks", {"pageSize": 1, "pageToken": one["nextPageToken"]}, who="cy"
    )["result"]
    assert rest["tasks"][0]["id"] == made["id"] and rest["nextPageToken"] == ""
    ended = rpc(region, SHARED, "CancelTask", {"id": made["id"]}, who="cy")
    assert ended["error"]["code"] == -32002
    over_rest = client.post(f"/a2a/{SHARED}/v1/tasks/{made['id']}:cancel", headers=headers)
    assert over_rest.status_code == 400
    assert over_rest.json()["error"]["details"][0]["reason"] == "TASK_NOT_CANCELABLE"


def test_another_persons_task_is_not_found(region) -> None:
    made = ask(region, SHARED, QUESTION, who="cy")["result"]["task"]
    for method in ("GetTask", "CancelTask", "SubscribeToTask"):
        found = rpc(region, SHARED, method, {"id": made["id"]}, who="bo")
        assert found["error"]["code"] == -32001, method
    other = rpc(region, CONFIGURED, "GetTask", {"id": made["id"]}, who="cy")
    assert other["error"]["code"] == -32001


def test_a_stream_opens_with_the_task_and_closes_at_its_end(region) -> None:
    body = {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "SendStreamingMessage",
        "params": {"message": message(QUESTION)},
    }
    one = region["client"].post(f"/a2a/{SHARED}", json=body, headers=auth("ana"))
    assert one.headers["content-type"].startswith("text/event-stream")
    events = [frame["result"] for frame in frames(one.text)]
    two = region["client"].post(
        f"/a2a/{SHARED}/v1/message:stream",
        json={"message": message(QUESTION)},
        headers=auth("ana"),
    )
    rest = frames(two.text)
    for found in (events, rest):
        assert found[0]["task"]["status"]["state"] == p.SUBMITTED
        assert all(len(event) == 1 for event in found)
        assert found[-1]["statusUpdate"]["status"]["state"] == p.COMPLETED
        assert [next(iter(event)) for event in found].count("artifactUpdate") == 1
        sequence = [next(iter(e.values()))["metadata"]["sequence"] for e in found[1:]]
        assert sequence == sorted(set(sequence))
    parts = [
        next(e["artifactUpdate"]["artifact"]["parts"] for e in found if "artifactUpdate" in e)
        for found in (events, rest)
    ]
    assert parts[0] == parts[1]


def test_no_version_header_is_answered_as_0_3(region) -> None:
    old = {
        "message": {
            "kind": "message",
            "messageId": str(uuid.uuid4()),
            "role": "user",
            "parts": [{"kind": "text", "text": QUESTION}],
        }
    }
    task = rpc(region, SHARED, "message/send", old, version=None)["result"]
    assert task["kind"] == "task" and task["status"]["state"] == "completed"
    kinds = {part["kind"] for part in task["artifacts"][0]["parts"]}
    assert kinds == {"text", "data"}
    held = rpc(region, SHARED, "tasks/get", {"id": task["id"]}, version="0.3")["result"]
    assert held["id"] == task["id"] and held["kind"] == "task"
    assert rpc(region, SHARED, "SendMessage", old, version=None)["error"]["code"] == -32601
    assert rpc(region, SHARED, "message/send", old)["error"]["code"] == -32601
    old["message"]["messageId"] = str(uuid.uuid4())
    body = {"jsonrpc": "2.0", "id": 1, "method": "message/stream", "params": old}
    stream = region["client"].post(f"/a2a/{SHARED}", json=body, headers=auth("ana", None))
    events = [frame["result"] for frame in frames(stream.text)]
    assert events[0]["kind"] == "task" and events[-1]["kind"] == "status-update"
    assert events[-1]["final"] is True and events[-1]["status"]["state"] == "completed"


def test_an_unknown_version_and_a_bad_request_have_their_own_errors(region) -> None:
    wrong = rpc(region, SHARED, "GetTask", {"id": "x"}, version="9.9")
    assert wrong["error"]["code"] == -32009
    assert rpc(region, SHARED, "Nope", {})["error"]["code"] == -32601
    assert rpc(region, SHARED, "SendMessage", {})["error"]["code"] == -32602
    broken = region["client"].post(f"/a2a/{SHARED}", content=b"{", headers=auth("ana"))
    assert broken.json()["error"]["code"] == -32700
    picture = message("")
    picture["parts"] = [{"raw": "AAAA", "mediaType": "image/png"}]
    assert rpc(region, SHARED, "SendMessage", {"message": picture})["error"]["code"] == -32005


def test_the_same_message_is_never_run_twice(region) -> None:
    sent = message(QUESTION)
    first = rpc(region, SHARED, "SendMessage", {"message": sent})
    assert first["result"]["task"]["metadata"]["nonce"]
    replay = rpc(region, SHARED, "SendMessage", {"message": sent})
    assert replay["error"]["data"][0]["reason"] == "MESSAGE_REPLAYED"
    over_rest = region["client"].post(
        f"/a2a/{SHARED}/v1/message:send", json={"message": sent}, headers=auth("ana")
    )
    assert over_rest.status_code == 409


def test_an_empty_question_is_asked_for_and_then_answered(region) -> None:
    task = ask(region, SHARED, "   ")["result"]["task"]
    assert task["status"]["state"] == p.INPUT_REQUIRED
    assert task["status"]["message"]["parts"][0]["text"]
    done = ask(region, SHARED, QUESTION, message={"taskId": task["id"]})["result"]["task"]
    assert done["id"] == task["id"] and done["status"]["state"] == p.COMPLETED
    assert [turn["role"] for turn in done["history"]] == ["ROLE_USER", "ROLE_AGENT", "ROLE_USER"]
    late = ask(region, SHARED, "More?", message={"taskId": task["id"]})
    assert late["error"]["code"] == -32004


def test_a_question_over_the_limit_is_rejected(region) -> None:
    task = ask(region, SHARED, "why " * 1100)["result"]["task"]
    assert task["status"]["state"] == p.REJECTED


def test_a_context_carries_the_conversation(region, monkeypatch) -> None:
    seen: list[Any] = []
    real = assistant.answer

    def spy(services: Any, request: Any, **kwargs: Any) -> Any:
        seen.append(request)
        return real(services, request, **kwargs)

    monkeypatch.setattr(assistant, "answer", spy)
    first = ask(region, SHARED, QUESTION)["result"]["task"]
    ask(region, SHARED, "And the crew?", message={"contextId": first["contextId"]})
    ask(region, SHARED, "And?", who="cy", message={"contextId": first["contextId"]})
    assert not seen[0].history
    assert [turn["role"] for turn in seen[1].history] == ["user", "assistant"]
    assert not seen[2].history


@pytest.fixture
def held_answer(monkeypatch) -> Iterator[threading.Event]:
    from pheasant import cancel_scope

    release = threading.Event()
    real = assistant.answer

    def slow(services: Any, request: Any, **kwargs: Any) -> Any:
        while not release.wait(0.05):
            cancel_scope.check()
        return real(services, request, **kwargs)

    monkeypatch.setattr(assistant, "answer", slow)
    yield release
    release.set()


def test_cancel_stops_the_run_and_the_stream_says_so(region, held_answer) -> None:
    started = ask(region, SHARED, QUESTION, params={"configuration": {"returnImmediately": True}})
    task_id = started["result"]["task"]["id"]
    wait_for(lambda: a2a_store.task_row(region["state"], task_id)["state"] == p.WORKING)
    got: list[dict[str, Any]] = []

    def follow() -> None:
        body = {"jsonrpc": "2.0", "id": 1, "method": "SubscribeToTask", "params": {"id": task_id}}
        text = region["client"].post(f"/a2a/{SHARED}", json=body, headers=auth("ana")).text
        got.extend(frame["result"] for frame in frames(text))

    reader = threading.Thread(target=follow)
    reader.start()
    time.sleep(0.5)
    ended = rpc(region, SHARED, "CancelTask", {"id": task_id})["result"]
    assert ended["status"]["state"] == p.CANCELED
    reader.join(20)
    assert "task" in got[0] and got[-1]["statusUpdate"]["status"]["state"] == p.CANCELED
    wait_for(lambda: a2a_tasks.running(task_id) is None)
    assert a2a_store.task_row(region["state"], task_id)["state"] == p.CANCELED
    again = rpc(region, SHARED, "SubscribeToTask", {"id": task_id})
    assert again["error"]["code"] == -32004


def test_a_cancel_on_another_replica_stops_this_one(region, held_answer) -> None:
    started = ask(region, SHARED, QUESTION, params={"configuration": {"returnImmediately": True}})
    task_id = started["result"]["task"]["id"]
    run = a2a_tasks.running(task_id)
    a2a_store.request_cancel(region["state"], task_id)
    wait_for(lambda: run.stop.is_set() and a2a_tasks.running(task_id) is None)
    assert a2a_store.task_row(region["state"], task_id)["state"] == p.CANCELED


def test_a_task_its_process_lost_is_failed_not_left_running(region) -> None:
    task = ask(region, SHARED, QUESTION)["result"]["task"]
    wait_for(lambda: a2a_tasks.running(task["id"]) is None)
    region["state"].execute(
        "UPDATE a2a_tasks SET state=?, updated_at='2020-01-01T00:00:00.000000Z' WHERE task_id=?",
        (p.WORKING, task["id"]),
    )
    a2a_tasks.beat(region["services"])
    found = rpc(region, SHARED, "GetTask", {"id": task["id"]})["result"]
    assert found["status"]["state"] == p.FAILED


def test_every_task_is_recorded_with_its_caller_state_and_surface(region) -> None:
    from pheasant.telemetry.interactions import process_buffer

    task = ask(region, SHARED, "Who rehearses the drill, for the record?", who="cy")
    task_id = task["result"]["task"]["id"]
    rows = (
        region["client"]
        .get(f"/agents/tasks?knowledge_base={SHARED}", headers=auth("ana", None))
        .json()["tasks"]
    )
    row = next(item for item in rows if item["task_id"] == task_id)
    assert row["surface"] == "a2a" and row["principal"] == "cy@example.com"
    assert row["state"] == p.COMPLETED and row["knowledge_base"] == SHARED
    assert row["duration_ms"] > 0 and row["first_event_ms"] is not None
    stored = a2a_store.task_row(region["state"], task_id)
    assert stored["workspace_id"]
    refused = region["client"].get(
        f"/agents/tasks?knowledge_base={SHARED}", headers=auth("bo", None)
    )
    assert refused.status_code == 403
    buffer = process_buffer()
    assert buffer is not None
    buffer.flush()
    logged = region["state"].rows(
        "SELECT modality, principal, query_text FROM interaction_events WHERE operation=? "
        "AND trace_id=?",
        ("a2a.task", stored["trace_id"]),
    )
    assert logged and logged[0]["modality"] == "a2a"
    assert logged[0]["principal"] == "cy@example.com"


def test_publishing_is_off_until_an_owner_turns_it_on(region) -> None:
    client = region["client"]
    status = client.get(f"/agents?knowledge_base={UNPUBLISHED}", headers=auth("ana", None)).json()
    assert status["published"]["published"] is False
    assert set(status["published"]["endpoints"]) == {"card", "jsonrpc", "http_json"}
    ui = Path(__file__).parents[1] / "ui" / "src" / "api" / "agents.ts"
    assert all(f"  {name}: string;" in ui.read_text("utf-8") for name in ("jsonrpc", "http_json"))
    for who in ("bo", "dana"):
        refused = client.put(
            f"/agents/publication?knowledge_base={SHARED}", json={}, headers=auth(who, None)
        )
        assert refused.status_code == 403, who
    private = client.put(
        f"/agents/publication?knowledge_base={PRIVATE}", json={}, headers=auth("dana", None)
    )
    assert private.status_code == 409 and private.json()["code"] == "A2A_NOT_PUBLISHABLE"


def test_publish_and_unpublish_are_the_same_on_http_and_mcp(region) -> None:
    client, tools = region["client"], region["tools"]
    path = f"/agents/publication?knowledge_base={UNPUBLISHED}"
    body = {"name": "Drafts", "description": "Plans being written.", "tags": ["plans"]}
    over_http = client.put(path, json=body, headers=auth("ana", None)).json()
    gone = client.delete(path, headers=auth("ana", None)).json()
    options = {"description": "Plans being written.", "tags": ["plans"]}
    over_mcp = tools.agents(UNPUBLISHED, "publish", "Drafts", options=options)
    left = tools.agents(UNPUBLISHED, "unpublish")

    def shape(found: dict[str, Any]) -> dict[str, Any]:
        moving = ("published_at", "published_by", "endpoints", "workspace_endpoints", "can_change")
        return {key: value for key, value in found.items() if key not in moving}

    assert shape(over_http) == shape(over_mcp) and over_http["published"]
    assert shape(gone) == shape(left) and not gone["published"]
    answer = ask(region, UNPUBLISHED, "What is planned?")
    assert answer["error"]["data"][0]["reason"] == "AGENT_NOT_FOUND"


def test_going_private_withdraws_the_agent(region, monkeypatch) -> None:
    from pheasant.persistence import private_scope
    from pheasant.services import kb_access, kb_scope

    tools = region["tools"]
    tools.create_knowledge_base("Passing", placement="pool")
    a2a_publish.publish(region["services"], "passing")
    assert card(region, "passing")["name"]
    monkeypatch.setattr(private_scope, "enforced", lambda: True)
    region["state"].execute(
        "UPDATE knowledge_base_lifecycle SET owner='local' WHERE kb_id='passing'"
    )
    kb_scope.invalidate()
    kb_access.set_access(
        region["services"], "passing", kb_access.AccessChange(visibility="private")
    )
    assert a2a_store.published(region["state"], "passing") is None
    found = region["client"].get("/a2a/passing/.well-known/agent-card.json")
    assert found.status_code == 404


def test_a_card_is_signed_when_a_key_is_set(region, monkeypatch) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    text = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    monkeypatch.setenv("PHEASANT_A2A_SIGNING_KEY", text)
    found = card(region, SHARED)
    keys = region["client"].get("/.well-known/a2a-jwks.json").json()["keys"]
    assert signing.header_of(found["signatures"][0])["alg"] == "ES256"
    assert signing.verify(found, found["signatures"][0], keys[0])
    assert "d" not in keys[0]
    changed = {**found, "description": "Something else"}
    assert not signing.verify(changed, found["signatures"][0], keys[0])


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/hook",
        "https://127.0.0.1/hook",
        "https://localhost/hook",
        "https://10.1.2.3/hook",
        "https://192.168.1.10/hook",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/hook",
        "https://[::ffff:127.0.0.1]/hook",
        "https://[fd00::1]/hook",
        "https://100.64.0.1/hook",
        "https://0.0.0.0/hook",
        "https://2130706433/hook",
        "https://user:pw@example.com/hook",
        "file:///etc/passwd",
    ],
)
def test_a_webhook_may_not_point_inside(region, url) -> None:
    task = ask(region, SHARED, " ")["result"]["task"]
    found = rpc(
        region, SHARED, "CreateTaskPushNotificationConfig", {"taskId": task["id"], "url": url}
    )
    assert found["error"]["code"] == -32602, found


def test_a_name_that_turns_private_later_is_refused_at_delivery(region, monkeypatch) -> None:
    from pheasant.security import pinned_http
    from pheasant.services import a2a_push

    addresses = ["93.184.216.34"]
    monkeypatch.setattr(pinned_http, "resolve", lambda host, port: list(addresses))
    task = ask(region, SHARED, " ")["result"]["task"]
    made = rpc(
        region,
        SHARED,
        "CreateTaskPushNotificationConfig",
        {"taskId": task["id"], "url": "https://hooks.example.com/a", "id": "one"},
    )["result"]
    assert made == {"id": "one", "taskId": task["id"], "url": "https://hooks.example.com/a"}
    addresses[:] = ["10.0.0.5"]
    row = a2a_store.pushes(region["state"], task["id"])[0]
    assert not a2a_push.deliver(region["services"], row, "nonce", 1, {"statusUpdate": {}})
    held = a2a_store.pushes(region["state"], task["id"])[0]
    assert held["last_outcome"].startswith("refused")


def test_push_config_is_the_same_on_both_bindings_and_is_delivered(region, monkeypatch) -> None:
    from pheasant.security import pinned_http

    monkeypatch.setattr(pinned_http, "resolve", lambda host, port: ["93.184.216.34"])
    sent: list[tuple[dict, dict]] = []

    def post(url: str, body: bytes, headers: dict[str, str], timeout: float) -> Any:
        pinned_http.public_target(url)
        sent.append((headers, json.loads(body)))
        return pinned_http.Reply(200, {}, b"")

    monkeypatch.setattr(pinned_http, "post", post)
    client, headers = region["client"], auth("ana")
    task = ask(region, SHARED, " ")["result"]["task"]
    base = f"/a2a/{SHARED}/v1/tasks/{task['id']}/pushNotificationConfigs"
    config = {
        "url": "https://hooks.example.com/a",
        "id": "one",
        "token": "tok",
        "authentication": {"scheme": "Bearer", "credentials": "s3cret"},
    }
    over_rest = client.post(base, json=config, headers=headers).json()
    over_rpc = rpc(
        region, SHARED, "CreateTaskPushNotificationConfig", {"taskId": task["id"], **config}
    )["result"]
    assert over_rest == over_rpc and "s3cret" not in json.dumps(over_rest)
    stored = json.dumps(a2a_store.pushes(region["state"], task["id"]))
    assert "s3cret" not in stored
    named = {"taskId": task["id"], "id": "one"}
    got = rpc(region, SHARED, "GetTaskPushNotificationConfig", named)["result"]
    assert got == client.get(f"{base}/one", headers=headers).json() == over_rest
    listed = rpc(region, SHARED, "ListTaskPushNotificationConfigs", {"taskId": task["id"]})
    assert listed["result"] == client.get(base, headers=headers).json()

    ask(region, SHARED, QUESTION, message={"taskId": task["id"]})
    wait_for(
        lambda: any(
            body.get("statusUpdate", {}).get("status", {}).get("state") == p.COMPLETED
            for _, body in sent
        )
    )
    given, body = next(item for item in sent if "statusUpdate" in item[1])
    assert given["Authorization"] == "Bearer s3cret"
    assert given["X-A2A-Notification-Token"] == "tok"
    assert body["statusUpdate"]["metadata"]["nonce"] == task["metadata"]["nonce"]
    assert client.delete(f"{base}/one", headers=headers).status_code == 200
    assert rpc(region, SHARED, "DeleteTaskPushNotificationConfig", named)["result"] == {}
    assert "error" in rpc(region, SHARED, "GetTaskPushNotificationConfig", named)


def test_a_remote_question_never_reaches_live_sources_the_web_or_a_command(
    region, monkeypatch
) -> None:
    seen: list[Any] = []

    def spy(services: Any, request: Any, **kwargs: Any) -> Any:
        seen.append(request)
        return {"answer": "ok", "citations": []}

    monkeypatch.setattr(assistant, "answer", spy)
    for text in ("@web on what is new?", "@watch the launch", "@remove launch.md", "@linear x"):
        ask(region, SHARED, text)
    assert len(seen) == 4
    for request in seen:
        assert "@" not in request.question.split()[0]
        assert request.live == "exclude" and request.web == "off" and request.save is False


def test_too_many_messages_a_minute_are_refused(region, monkeypatch) -> None:
    monkeypatch.setattr(region["config"].server.a2a, "tasks_per_minute", 2)
    region["state"].execute("DELETE FROM a2a_messages WHERE principal='bo@example.com'")
    codes = []
    for _ in range(3):
        answer = region["client"].post(
            f"/a2a/{SHARED}/v1/message:send",
            json={"message": message(QUESTION)},
            headers=auth("bo"),
        )
        codes.append(answer.status_code)
    assert codes == [200, 200, 429]


def test_the_switch_turns_the_whole_surface_off(region, monkeypatch) -> None:
    monkeypatch.setattr(region["config"].server.a2a, "enabled", False)
    assert region["client"].get(f"/a2a/{SHARED}/.well-known/agent-card.json").status_code == 404
    assert ask(region, SHARED, QUESTION)["error"]["data"][0]["reason"] == "AGENT_NOT_FOUND"


def test_answers_wait_for_arrivals_to_be_acknowledged_first(monkeypatch) -> None:
    from threading import Event, Thread

    from pheasant.services import a2a_tasks

    monkeypatch.setattr(a2a_tasks, "ARRIVALS_FIRST_SECONDS", 30.0)
    answering = Event()
    with a2a_tasks.arriving():
        worker = Thread(target=lambda: (a2a_tasks._arrivals_first(), answering.set()))
        worker.start()
        assert not answering.wait(0.2)
    assert answering.wait(5)
    worker.join()
    monkeypatch.setattr(a2a_tasks, "ARRIVALS_FIRST_SECONDS", 0.05)
    with a2a_tasks.arriving():
        a2a_tasks._arrivals_first()


def test_an_outside_agent_gets_a_brief_and_can_only_propose(region, monkeypatch) -> None:
    def never(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a brief or a finding needs no model")

    monkeypatch.setattr(assistant, "answer", never)
    assert {"brief", "propose-finding"} <= {skill["id"] for skill in card(region, SHARED)["skills"]}
    task = ask(
        region,
        SHARED,
        "Plan the zeppelin launch window",
        message={"metadata": {"skillId": "brief"}},
    )["result"]["task"]
    assert task["status"]["state"] == p.COMPLETED
    assert "launch.md" in json.dumps(task["artifacts"])
    proposal = ask(
        region,
        SHARED,
        "The zeppelin launch window opens on the ninth",
        message={
            "metadata": {
                "skillId": "propose-finding",
                "agent": "partner",
                "evidence": [{"source": "notes", "path": "launch.md"}],
            }
        },
    )["result"]["task"]
    assert proposal["status"]["state"] == p.COMPLETED
    left = proposal["artifacts"][0]["parts"][0]["data"]
    assert left["state"] == "proposed"
    sharing = ask(
        region, SHARED, "x", message={"metadata": {"skillId": "propose-finding", "evidence": []}}
    )["result"]["task"]
    assert sharing["status"]["state"] == p.REJECTED
