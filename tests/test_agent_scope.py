from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pheasant.registry import kb_names
from pheasant.services import agent_scope, agent_talk, manage_hear, request_plan
from tests.test_knowledge_gaps import _region
from tests.test_schedules import ASK
from tests.test_schedules import region as tasks  # noqa: F401

HEADER = "x-pheasant-knowledge-base"
OTHER = "q3-launch"


@pytest.fixture
def region(tmp_path: Path) -> dict[str, Any]:
    region = _region(tmp_path)
    kb_names.invalidate()
    made = region["client"].post("/knowledge-bases", json={"name": "Q3 launch"})
    assert made.status_code in (200, 201), made.text
    yield region
    kb_names.invalidate()


def _talk(region: dict[str, Any], text: str, scope: str, kb: str = "", **more: Any) -> dict:
    body = {"text": text, "answer": False, "scope": scope, **more}
    reply = region["client"].post("/agent/talk", json=body, headers={HEADER: kb} if kb else {})
    assert reply.status_code == 200, reply.text
    return reply.json()


def _act(region: dict[str, Any], card: dict[str, Any], scope: str, kb: str = "") -> Any:
    body = {"action": card["action"], "code": card["code"], "scope": scope}
    body["conversation_id"] = card["session"]
    headers = {HEADER: kb} if kb else {}
    return region["client"].post("/agent/actions", json=body, headers=headers)


def _kinds(reply: dict[str, Any]) -> list[str]:
    return [part["type"] for part in reply["parts"]]


def _options(reply: dict[str, Any]) -> list[str]:
    assert reply["parts"][0]["text"].startswith("Which knowledge base?"), reply
    return [option["say"] for option in reply["parts"][1]["options"]]


OUTSIDE = (
    "create a knowledge base called Autumn",
    "show my knowledge bases",
    "archive Q3 launch",
    "copy source docs to Q3 launch",
    "add https://example.com/a to Q3 launch",
    "rename Q3 launch to Autumn",
    "remove the source docs from Q3 launch",
    "In Q3 launch: sync docs",
    "archive the knowledge base Moon base",
)


def test_chat_hands_over_what_is_outside_the_open_knowledge_base(region):
    for said in OUTSIDE:
        reply = _talk(region, said, "knowledge_base")
        assert _kinds(reply) == ["text", "link"], (said, reply)
        assert "works only in" in reply["parts"][0]["text"]
        assert reply["parts"][1]["to"].startswith("/agent?say=")
        assert reply["knowledge_base"] == region["config"].knowledge_base_id


def test_chat_still_changes_the_open_knowledge_base(region):
    [card] = _talk(region, "sync docs", "knowledge_base")["parts"]
    assert card["action"]["source"] == "docs" and "knowledge_base" not in card
    [card] = _talk(region, "rename this to Autumn", "knowledge_base", OTHER)["parts"]
    assert card["action"] == {"do": "rename", "knowledge_base": OTHER, "name": "Autumn"}
    assert _act(region, card, "knowledge_base", OTHER).status_code == 200


def test_an_action_cannot_leave_the_scope_its_card_was_made_in(region):
    [card] = _talk(region, "rename Q3 launch to Autumn", "workspace")["parts"]
    refused = _act(region, card, "knowledge_base")
    assert (refused.status_code, refused.json()["code"]) == (409, "OUTSIDE_KNOWLEDGE_BASE")
    inside = _act(region, card, "knowledge_base", OTHER)
    assert (inside.status_code, inside.json()["code"]) == (409, "ACTION_CHANGED")
    assert _act(region, card, "workspace").status_code == 200


def test_the_agent_finds_the_one_that_holds_a_source_and_asks_when_several_do(region):
    [card] = _talk(region, "sync docs", "workspace")["parts"]
    home = region["config"].knowledge_base_id
    assert card["knowledge_base"] == home and card["knowledge_base_name"]

    [copy] = _talk(region, "copy source docs to Q3 launch", "workspace")["parts"]
    assert _act(region, copy, "workspace").status_code == 200
    says = _options(_talk(region, "sync docs", "workspace"))
    assert len(says) == 2 and "In Q3 launch: sync docs" in says
    [card] = _talk(region, "In Q3 launch: sync docs", "workspace")["parts"]
    assert card["action"]["source"] == f"{OTHER}~docs" and card["knowledge_base"] == OTHER


def test_the_agent_never_assumes_a_knowledge_base(region):
    for said in ("add https://example.com/a", "rename it to Autumn"):
        assert len(_options(_talk(region, said, "workspace", OTHER))) == 2
    assert _talk(region, "add https://example.com/a", "workspace")["knowledge_base"] is None


def test_a_question_goes_to_all_or_to_the_one_named(region):
    [part] = _talk(region, "What does the guide say about search?", "workspace")["parts"]
    assert part.pop("session").startswith("s-")
    assert part == {"type": "question", "question": "What does the guide say about search?"}
    [part] = _talk(region, "In Q3 launch: what does the guide say?", "workspace")["parts"]
    assert (part["question"], part["knowledge_base"]) == ("what does the guide say?", OTHER)


def test_an_answer_reads_every_knowledge_base(region):
    client, engine = region["client"], region["tools"].engine
    [copy] = _talk(region, "copy source docs to Q3 launch", "workspace")["parts"]
    assert _act(region, copy, "workspace").status_code == 200
    engine.sync_source(f"{OTHER}~docs", "full")
    body = {"text": "How does hybrid retrieval work?", "scope": "workspace"}
    [part] = client.post("/agent/talk", json=body).json()["parts"]
    sources = {cited["source_id"] for cited in part["answer"]["citations"]}
    assert sources == {"docs", f"{OTHER}~docs"}, part["answer"]["citations"]
    here = client.post("/agent/talk", json={**body, "scope": "knowledge_base"}).json()["parts"]
    assert {cited["source_id"] for cited in here[0]["answer"]["citations"]} == {"docs"}


def test_what_the_knowledge_bases_hold_is_listed_for_all_of_them(region):
    client, engine = region["client"], region["tools"].engine
    [copy] = _talk(region, "copy source docs to Q3 launch", "workspace")["parts"]
    assert _act(region, copy, "workspace").status_code == 200
    engine.sync_source(f"{OTHER}~docs", "full")

    def ask(text: str, scope: str = "workspace") -> dict[str, Any]:
        [part] = client.post("/agent/talk", json={"text": text, "scope": scope}).json()["parts"]
        return part["answer"]

    listed = ask("list all sources")
    assert "in 2 knowledge bases." in listed["answer"] and "### Q3 launch" in listed["answer"]
    held = listed["inventory"]["result"]["knowledge_bases"]
    assert {one["id"] for one in held} == {region["config"].knowledge_base_id, OTHER}
    total = sum(one["result"]["totals"]["documents"] for one in held)
    assert ask("how many documents are there?")["answer"].startswith(f"**{total} documents**")
    assert ask("list all documents")["answer"].count("### ") == 2
    assert "###" not in ask("list all sources", "knowledge_base")["answer"]


def test_a_correction_goes_where_the_answer_came_from(region):
    page = {"source": "docs", "path": "guide/search.md"}
    before = {"question": "How?", "answer": "Slowly [1].", "documents": [page]}
    said = "That's wrong, it is fast"
    [draft] = _talk(region, said, "workspace", previous=before)["parts"]
    assert (draft["type"], draft["documents"]) == ("correction", [page])
    assert draft["knowledge_base"] == region["config"].knowledge_base_id
    unknown = _talk(region, said, "workspace", previous={**before, "documents": []})
    assert _options(unknown)[0].endswith(said)


def test_a_caller_that_names_nothing_works_across_all_and_one_that_names_one_stays_there(region):
    context = region["tools"].services
    say = lambda **more: agent_talk.reply(context, agent_talk.Say("limits", **more))  # noqa: E731
    assert (say()["scope"], say()["knowledge_base"]) == ("workspace", None)
    assert say(knowledge_base=OTHER)["scope"] == "knowledge_base"
    assert say(knowledge_base=OTHER, scope="workspace")["knowledge_base"] == OTHER
    wrong = region["client"].post("/agent/talk", json={"text": "limits", "scope": "world"})
    assert wrong.status_code in (400, 422)


def test_the_model_is_only_told_about_what_is_in_scope(region):
    context = region["tools"].services
    inside = request_plan._names(context, agent_scope.resolve(context, "knowledge_base"))
    assert OTHER not in inside and "(open now)" in inside
    everywhere = request_plan._names(context, agent_scope.resolve(context, "workspace"))
    assert OTHER in everywhere and "(open now)" not in everywhere


def test_a_knowledge_base_a_person_cannot_open_is_not_in_the_agents_reach(region, monkeypatch):
    from pheasant.services import kb_scope, knowledge_bases

    monkeypatch.setattr(kb_scope, "visible", lambda *_: False)
    context = region["tools"].services
    scope = agent_scope.resolve(context, "workspace")
    assert scope.bases == (region["config"].knowledge_base_id,) and not scope.across
    assert OTHER not in {one["id"] for one in knowledge_bases.list_all(context)}
    assert manage_hear.find_base(context, "Q3 launch", scope) is None


def test_tasks_are_gathered_from_every_knowledge_base(tasks):  # noqa: F811
    client = tasks.client
    assert client.post("/knowledge-bases", json={"name": "Q3 launch"}).status_code in (200, 201)
    tasks.make()

    def say(text: str, scope: str) -> dict[str, Any]:
        body = {"text": text, "tz": "UTC", "answer": False, "scope": scope}
        return client.post("/agent/talk", json=body).json()

    options = say(ASK, "workspace")["parts"][1]["options"]
    said = next(one["say"] for one in options if one["label"] == "Q3 launch")
    [card] = say(said, "workspace")["parts"]
    assert (card["type"], card["knowledge_base"]) == ("card", OTHER)
    body = {"text": card["ask"], "tz": "UTC", "confirm": card["card"]["confirm"]}
    saved = client.post("/schedules", json=body, headers={HEADER: OTHER})
    assert saved.json()["saved"], saved.text

    everywhere = [p for p in say("my tasks", "workspace")["parts"] if p["type"] == "task"]
    assert {part["knowledge_base"] for part in everywhere} == {
        tasks.context.config.knowledge_base_id,
        OTHER,
    }
    here = [part for part in say("my tasks", "knowledge_base")["parts"] if part["type"] == "task"]
    assert len(here) == 1 and "knowledge_base" not in here[0]
