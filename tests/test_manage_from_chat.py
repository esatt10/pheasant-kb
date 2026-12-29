from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pheasant.assistant import manage_words as words
from pheasant.registry import kb_names
from pheasant.services import agent_talk
from tests.test_knowledge_gaps import _region

READ = {
    "create a knowledge base called Q3 launch for 30 days": (
        words.CREATE,
        {"name": "Q3 launch", "days": 30, "targets": []},
    ),
    "Can you make a private KB named Payroll?": (
        words.CREATE,
        {"name": "Payroll", "days": None, "targets": [], "visibility": "private"},
    ),
    "set up a new knowledge base for Acme with https://acme.example/docs": (
        words.CREATE,
        {"name": "Acme", "days": None, "targets": ["https://acme.example/docs"]},
    ),
    "copy the knowledge base Q3 launch to Q4 launch": (
        words.COPY,
        {"kb": "Q3 launch", "name": "Q4 launch"},
    ),
    "please rename q3-launch to Autumn launch.": (
        words.RENAME,
        {"kb": "q3-launch", "name": "Autumn launch"},
    ),
    "make Q3 launch visible to everyone": (
        words.SHOW_TO,
        {"kb": "Q3 launch", "visibility": "everyone"},
    ),
    "add dana@example.com to Q3 launch": (
        words.JOIN,
        {"person": "dana@example.com", "kb": "Q3 launch"},
    ),
    "remove dana@example.com from the kb Q3 launch": (
        words.LEAVE,
        {"person": "dana@example.com", "kb": "Q3 launch"},
    ),
    "keep Q3 launch for 2 weeks": (words.KEEP, {"kb": "Q3 launch", "days": 14}),
    "archive Q3 launch": (words.ARCHIVE, {"kb": "Q3 launch"}),
    "bring back the knowledge base Q3 launch": (words.RESTORE, {"kb": "Q3 launch"}),
    "delete the knowledge base Q3 launch": (words.REMOVE, {"kb": "Q3 launch"}),
    "add https://example.com/a to Q3 launch": (
        words.ADD_SOURCE,
        {"target": "https://example.com/a", "kb": "Q3 launch"},
    ),
    "move notes from Q3 launch to Q4 launch": (
        words.MOVE_SOURCE,
        {"source": "notes", "origin": "Q3 launch", "kb": "Q4 launch"},
    ),
    "copy source notes to Q4 launch": (
        words.COPY_SOURCE,
        {"source": "notes", "kb": "Q4 launch"},
    ),
    "remove the source notes from Q3 launch": (
        words.REMOVE_SOURCE,
        {"source": "notes", "kb": "Q3 launch"},
    ),
    "sync docs every 6 hours": (words.SCHEDULE, {"source": "docs", "hours": 6}),
    "sync docs now": (words.SYNC, {"source": "docs"}),
    "pause syncing docs": (words.PAUSE, {"source": "docs"}),
    "show my knowledge bases": (words.KBS, {}),
    "never used sources": (words.USED, {"sort": "never", "what": "sources"}),
    "how often is docs used?": (words.USED, {"source": "docs"}),
}
QUESTIONS = (
    "How do I create a knowledge base?",
    "What does the archive command delete?",
    "archive the old invoices",
    "move the deadline to Friday",
    "update the runbook",
    "Rename the API to v2",
    "keep me posted",
    "make the build faster",
    "delete the temp files",
    "stop the filewatch daemon",
    "sync my calendar",
)


@pytest.fixture
def region(tmp_path: Path) -> dict[str, Any]:
    region = _region(tmp_path)
    kb_names.invalidate()
    yield region
    kb_names.invalidate()


def test_plain_words_are_read():
    heard = {said: words.read(said) for said in READ}
    assert {said: (one.do, one.values) for said, one in heard.items() if one} == READ


def _say(region: dict[str, Any], text: str, **more: Any) -> dict[str, Any]:
    reply = region["client"].post("/agent/talk", json={"text": text, "answer": False, **more})
    assert reply.status_code == 200, reply.text
    return reply.json()


def _card(region: dict[str, Any], text: str) -> dict[str, Any]:
    reply = _say(region, text)
    cards = [part for part in reply["parts"] if part["type"] == "action"]
    assert len(cards) == 1, reply
    return cards[0]


def _confirm(region: dict[str, Any], card: dict[str, Any], status: int = 200) -> dict[str, Any]:
    body = {key: card[key] for key in ("action", "code")}
    body["conversation_id"] = card["session"]
    reply = region["client"].post("/agent/actions", json=body)
    assert reply.status_code == status, reply.text
    return reply.json()


def _do(region: dict[str, Any], text: str) -> dict[str, Any]:
    return _confirm(region, _card(region, text))


def _kbs(region: dict[str, Any]) -> dict[str, dict[str, Any]]:
    listed = region["client"].get("/knowledge-bases").json()["knowledge_bases"]
    return {one["id"]: one for one in listed}


def test_a_question_or_another_topic_is_not_taken_as_an_order(region):
    taken = {said: _say(region, said)["intent"] for said in QUESTIONS}
    assert set(taken.values()) == {"question"}, taken


def test_a_knowledge_base_is_made_renamed_archived_restored_and_removed_from_chat(region):
    before = set(_kbs(region))
    card = _card(region, "Create a knowledge base called Q3 launch for 30 days")
    assert set(_kbs(region)) == before
    made = _confirm(region, card)
    assert made["open"] == "q3-launch"
    held = _kbs(region)["q3-launch"]
    assert (held["name"], held["kind"]) == ("Q3 launch", "short")
    assert _confirm(region, card, 409)["code"] == "KNOWLEDGE_BASE_EXISTS"

    _do(region, "rename Q3 launch to Autumn launch")
    assert _kbs(region)["q3-launch"]["name"] == "Autumn launch"
    _do(region, "keep Autumn launch forever")
    assert _kbs(region)["q3-launch"]["kind"] == "long"
    _do(region, "set the description of Autumn launch to Plans for the autumn")
    assert _kbs(region)["q3-launch"]["description"] == "Plans for the autumn"
    done = _do(region, "archive Autumn launch")
    assert _kbs(region)["q3-launch"]["lifecycle"] == "archived"
    _do(region, done["undo"])
    assert _kbs(region)["q3-launch"]["lifecycle"] == "active"

    card = _card(region, "delete the knowledge base Autumn launch")
    assert card["danger"] and "14 days" in str(card["rows"])
    done = _confirm(region, card)
    assert _kbs(region)["q3-launch"]["lifecycle"] == "purge_scheduled"
    assert done["can_undo"]
    undone = region["client"].post(f"/agent/steps/{done['step']}/undo")
    assert undone.status_code == 200, undone.text
    assert _kbs(region)["q3-launch"]["lifecycle"] == "active"


def test_a_card_shown_before_something_changed_does_nothing(region):
    _do(region, "create a knowledge base called Q3 launch")
    card = _card(region, "archive Q3 launch")
    _do(region, "rename Q3 launch to Autumn launch")
    assert _confirm(region, card, 409)["code"] == "ACTION_CHANGED"
    assert _kbs(region)["q3-launch"]["lifecycle"] == "active"
    forged = {**card, "action": {"do": "remove", "knowledge_base": "q3-launch"}}
    assert _confirm(region, forged, 409)["code"] == "ACTION_CHANGED"


def test_a_source_moves_between_knowledge_bases(region):
    sources = region["tools"].state
    _do(region, "create a knowledge base called Q3 launch")
    _do(region, "copy source docs to Q3 launch")
    assert sources.get_source("q3-launch~docs") and not sources.source_removed("docs")
    _do(region, "remove the source docs from Q3 launch")
    assert sources.source_removed("q3-launch~docs")
    _do(region, "move source docs to Q3 launch")
    assert sources.source_removed("docs") and not sources.source_removed("q3-launch~docs")
    assert sources.get_source("q3-launch~docs")


def test_a_source_is_paused_scheduled_and_resumed(region):
    def sync() -> dict[str, Any]:
        found = region["client"].get("/sync/pipelines/docs").json()
        return found["settings"]

    _do(region, "pause syncing docs")
    assert sync()["paused"] is True
    _do(region, "sync docs every 6 hours")
    assert (sync()["paused"], sync()["min_interval_seconds"]) == (False, 21600)


def test_an_unknown_name_says_what_there_is(region):
    reply = _say(region, "archive the knowledge base Moon base")
    assert reply["parts"][0]["tone"] == "problem" and "gaps" in reply["parts"][0]["text"]
    reply = _say(region, "remove the source moon")
    assert "docs" in reply["parts"][0]["text"]


def test_an_agent_sees_the_card_and_cannot_confirm_it(region):
    context = region["tools"].services
    _do(region, "create a knowledge base called Q3 launch")
    say = agent_talk.Say("archive Q3 launch", answer=False, by_agent=True)
    [card, note] = agent_talk.reply(context, say)["parts"]
    assert (card["type"], card["code"], note["type"]) == ("action", None, "text")


def test_what_there_is_and_how_it_is_used_is_told(region):
    shown = _say(region, "show my knowledge bases")["parts"][0]
    assert "2 documents" in str(shown["rows"])
    region["client"].post("/search", json={"query": "hybrid retrieval"})
    region["client"].get("/documents/content", params={"path": "guide/search.md"})
    used = _say(region, "most used sources")["parts"][0]
    assert "found 1" in str(used["rows"]) and "opened 1" in str(used["rows"])


def test_a_press_leaves_the_session_it_came_from_in_the_audit_trail(region):
    said = "create a knowledge base called Traced"
    [card] = _say(region, said, conversation_id="conv-traced-1")["parts"]
    body = {"action": card["action"], "code": card["code"], "conversation_id": "conv-traced-1"}
    assert region["client"].post("/agent/actions", json=body).status_code == 200
    events = region["client"].get("/audit").json()["events"]
    traced = [one for one in events if one["details"].get("agent_session") == "conv-traced-1"]
    assert traced and any(one["action"].startswith("knowledge_base") for one in traced)
    body["conversation_id"] = "not a session!"
    assert region["client"].post("/agent/actions", json=body).status_code == 422
