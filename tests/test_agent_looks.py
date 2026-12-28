from __future__ import annotations

import json
from typing import Any

import pytest

from pheasant.assistant import look_reader
from pheasant.assistant import request_reader as reader
from pheasant.registry import kb_names
from pheasant.services import agent_lookups, request_plan
from tests.test_knowledge_gaps import _region
from tests.test_plain_requests import Judge, Model

ASKED = (
    "What information is in each of my knowledge bases? I just want a quick summary of each of them"
)
HEADER = "x-pheasant-knowledge-base"
pytestmark = pytest.mark.module_database
LOOK = {"kind": "look", "look": [{"get": "contents"}]}


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    held = _region(tmp_path_factory.mktemp("looks"))
    kb_names.invalidate()
    made = held["client"].post("/knowledge-bases", json={"name": "Q3 launch"})
    assert made.status_code in (200, 201), made.text
    yield held
    kb_names.invalidate()


@pytest.fixture
def region(shared, monkeypatch):
    held = shared
    held["model"] = Model()
    monkeypatch.setattr(request_plan, "_model", lambda _context: held["model"])
    monkeypatch.setattr(request_plan, "_decider", lambda *_: None)
    return held


def _say(region: dict[str, Any], text: str, *replies: Any, kb: str = "", **more: Any) -> dict:
    region["model"].replies, region["model"].asked = list(replies), []
    body = {"text": text, "answer": False, "scope": "workspace", **more}
    reply = region["client"].post("/agent/talk", json=body, headers={HEADER: kb} if kb else {})
    assert reply.status_code == 200, reply.text
    return reply.json()


def _results(region: dict[str, Any], turn: int = -1) -> list[dict[str, Any]]:
    held = region["model"].asked[turn].split("RESULTS\n")[1].split("\n\nMESSAGE:")[0]
    return [json.loads(line) for line in held.splitlines()]


def test_what_is_in_each_knowledge_base_is_looked_up_and_answered(region):
    reply = _say(region, ASKED, LOOK, {"answer": "**Q3 launch** is empty."})
    assert reply["intent"] == "look"
    assert reply["parts"] == [{"type": "text", "text": "**Q3 launch** is empty.", "tone": "plain"}]
    [found] = _results(region)
    held = {one["name"]: one["found"] for one in found["knowledge_bases"]}
    assert len(held) == 2 and "sources" not in held["Q3 launch"]
    [docs] = [one for one in held.values() if one.get("sources")]
    assert docs["sources"][0]["source"] == "docs" and docs["sources"][0]["about"]
    assert docs["totals"]["documents"] and docs["newest_documents"]


@pytest.mark.parametrize("replies", [(None,), (LOOK, None), (LOOK, "sorry")])
def test_without_a_usable_model_the_results_are_shown_as_they_are(region, replies):
    reply = _say(region, ASKED, *replies)
    assert reply["intent"] == "look"
    text = reply["text"]
    assert "**Q3 launch**" in text and "Nothing yet." in text and "docs" in text
    assert "GET /" not in text and "describe_knowledge_base" not in text


def test_with_no_model_at_all_it_still_looks(region, monkeypatch):
    monkeypatch.setattr(request_plan, "_model", lambda _context: None)
    assert "**Q3 launch**" in _say(region, ASKED)["text"]


def test_the_chat_looks_only_at_the_open_knowledge_base(region):
    both = {"kind": "look", "look": [{"get": "contents"}, {"get": "contents", "kb": "Q3 launch"}]}
    said = "What information is in this knowledge base? A quick summary is enough"
    _say(region, said, both, {"answer": "Here."}, scope="knowledge_base")
    here, other = _results(region)
    assert [one["name"] for one in here["knowledge_bases"]] != ["Q3 launch"]
    assert len(here["knowledge_bases"]) == 1
    assert "that you can open here" in other["problem"]


def test_it_looks_again_when_the_first_look_was_not_enough(region):
    more = {"look": [{"get": "documents", "source": "docs", "kb": "acme"}, {"get": "contents"}]}
    kb = region["config"].knowledge_base_id
    more["look"][0]["kb"] = kb
    reply = _say(region, ASKED, LOOK, more, {"answer": "Two pages."})
    assert reply["text"] == "Two pages."
    first, second = _results(region)
    assert (first["lookup"], second["lookup"]) == ("contents", "documents")
    assert second["knowledge_bases"][0]["found"]["total"]


def test_a_change_that_depends_on_a_look_becomes_a_card_to_confirm(region):
    look = {"kind": "look", "look": [{"get": "syncs"}]}
    kb = region["config"].knowledge_base_id
    steps = {"do": [{"do": "sync_source", "source": "docs", "kb": kb}]}
    reply = _say(region, "Check which sources failed, then sync those again", look, steps)
    assert reply["intent"] == "manage"
    assert reply["parts"][0]["title"] == "Sync docs now" and reply["parts"][0]["code"]


@pytest.mark.parametrize("name", sorted(agent_lookups.LOOKUPS))
def test_every_lookup_answers_from_the_running_app(region, name):
    kb = region["config"].knowledge_base_id
    look = {"get": name, "kb": kb, **({"query": "search"} if name == "search" else {})}
    _say(region, ASKED, {"kind": "look", "look": [look]}, {"answer": "Done."})
    [found] = _results(region)
    [held] = found["knowledge_bases"]
    assert "found" in held, held
    if name == "search":
        assert held["found"]["passages"][0]["text"] and held["found"]["passages"][0]["document"]


def test_a_long_result_is_shortened_and_says_so():
    rows = [{"name": f"page-{n}", "text": "x" * 900, "source_id": "s"} for n in range(400)]
    said = agent_lookups.fitted({"rows": rows}, 6_000)
    held = json.loads(said)
    assert len(said) <= 6_000 and "more" in held["rows"][-1] and "source_id" not in said


def test_a_subject_is_still_answered_from_the_documents(region):
    for said in ("How do I pause a deployment?", "What does the refund policy say about teams?"):
        assert _say(region, said)["intent"] == "question"
        assert region["model"].asked == []


@pytest.mark.parametrize(
    ("said", "get"),
    [
        (ASKED, "contents"),
        ("Give me an overview of all my KBs", "contents"),
        ("Which of my sources failed to sync?", "syncs"),
        ("Are there any files with problems?", "problems"),
        ("Which unanswered questions do we have in this workspace", "unanswered"),
        ("Which sources are never used?", "usage"),
        ("Who can see these knowledge bases?", "access"),
        ("What does this knowledge base hold?", "contents"),
        ("When were my sources last synced?", "syncs"),
        ("Did any syncs fail?", "syncs"),
    ],
)
def test_common_questions_are_understood_without_a_model(said, get):
    assert [one.get for one in look_reader.by_words(said)] == [get]


@pytest.mark.parametrize(
    "said",
    [
        "sync my calendar",
        "What do our documents say about refunds?",
        "Which file formats does the parser support?",
        "What does each source file do in the billing service?",
        "How does the sync engine work?",
        "How do I create a knowledge base?",
        "What do the incident reports say about March?",
        "Describe our knowledge base architecture",
        "What sources does the paper cite?",
        "Summarize the refund policy",
    ],
)
def test_a_subject_in_the_documents_is_not_taken_for_a_look_without_a_model(said):
    assert look_reader.by_words(said) == ()


def test_a_question_about_the_app_is_weighed_apart_from_a_change():
    class Both(Judge):
        def decide(self, said: str, questions: Any) -> Any:
            assert [one["name"] for one in questions][0] == "about_here"
            return super().decide(said, questions)

    weighed = reader.weigh(ASKED, "", Both(0.9))
    assert weighed.change == 0 and weighed.look >= reader.LOOKS
    assert reader.weigh("What is a pheasant?", "", None) == reader.Weighed()


def test_a_source_that_failed_to_sync_is_named_first(region):
    state = region["tools"].services.state
    with state.conn:
        state.conn.execute("UPDATE sources SET last_status='remote_error' WHERE name='docs'")
    try:
        _say(region, ASKED, {"kind": "look", "look": [{"get": "syncs"}]}, {"answer": "docs."})
        found = {one["name"]: one["found"] for one in _results(region)[0]["knowledge_bases"]}
    finally:
        with state.conn:
            state.conn.execute("UPDATE sources SET last_status='healthy' WHERE name='docs'")
    [held] = [one for one in found.values() if one.get("sources")]
    assert held["failed_sources"] == ["docs"]
    assert held["sources"][0]["last_sync_failed"] and held["sources"][0]["status"] == "remote_error"
    assert found["Q3 launch"]["failed_sources"] == "none"


def test_a_new_or_stopped_source_is_not_called_failed():
    for status in (None, "healthy", "degraded", "registered", "cancelled", "disabled"):
        assert not agent_lookups._failed(status), status
    for status in ("remote_error", "failed", "timeout", "limit_exceeded", "error"):
        assert agent_lookups._failed(status), status
