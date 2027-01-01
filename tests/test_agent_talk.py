from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from pheasant.assistant import agent_words as words
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import prepared as store
from pheasant.services import agent_ready, agent_settings, agent_talk, assistant, prepared
from pheasant.services.agent_talk_text import TEXTS, as_text
from tests.drafting import FACT, named
from tests.test_always_on_agent import (  # noqa: F401
    BETTER,
    ME,
    Region,
    _change_the_page,
    _look,
    _prepared,
    region,
)
from tests.test_drafts import model  # noqa: F401
from tests.test_schedules import ASK

HEARD = {
    words.HELP: ("help", "What can you do?", "how does this work"),
    words.STATUS: ("status", "Are you on?", "what are you working on right now?"),
    words.READY: ("What's ready?", "What’s ready for me?", "anything new?", "ready"),
    words.CAUGHT_UP: ("catch me up", "What did I miss?", "show me my digest"),
    words.LOG: ("log", "What did you leave out?", "why are you so quiet?"),
    words.TASKS: ("my tasks", "Show my scheduled tasks", "what's scheduled?"),
    words.RESULTS: ("latest results", "show me the latest results"),
    words.FINDINGS: ("findings", "What did other agents learn?"),
    words.LIMITS: ("limits", "How much have you spent?"),
    words.PAUSE: ("pause", "Stop.", "please pause the agent", "pause for now"),
    words.RESUME: ("resume", "start again"),
    words.ON: ("turn on", "switch yourself on please"),
    words.OFF: ("turn off for me",),
}
QUESTIONS = (
    "What is ready to ship in release 4?",
    "How do I pause a deployment?",
    "Stop the filewatch daemon",
    "What are the rate limits of the API?",
    "help me write a runbook",
    "Why did the scheduled tasks fail last night?",
    "what's new in version 2?",
    "use the new API",
    "use 1234",
    "turn on the feature flag",
    "show me the results of the audit",
    "status of the migration",
)
ANSWER = {
    "answer": "It restarts at 05:30 [1].\n\n| Day | Time |\n|---|---|\n| Mon | 05:30 |",
    "citations": [{"index": 1, "title": "Restarts", "url": "https://docs.example.com/r"}],
}


def _say(region: Region, text: str = "", **more: Any) -> dict[str, Any]:  # noqa: F811
    return region.post("/agent/talk", text=text, **more)


def _kinds(reply: dict[str, Any]) -> list[str]:
    return [part["type"] for part in reply["parts"]]


@pytest.mark.parametrize("intent", HEARD)
def test_whole_phrases_are_heard(intent):
    assert {words.read(said).intent for said in HEARD[intent]} == {intent}


@pytest.mark.parametrize("question", QUESTIONS)
def test_a_question_that_only_contains_those_words_stays_a_question(question):
    assert words.read(question) is None


def test_the_opening_shows_what_is_ready_and_a_click_uses_exactly_that(region, model):  # noqa: F811
    draft, item = _prepared(region, model)
    opening = _say(region)
    [shown] = [part for part in opening["parts"] if part["type"] == "item"]
    assert (shown["item"]["id"], shown["usable"]) == (item["id"], True)
    assert FACT in opening["text"] and BETTER in opening["text"]

    stale = shown["code"][:-1] + ("0" if shown["code"][-1] != "0" else "1")
    refused = _say(region, f"use {stale}")
    assert refused["parts"][0]["tone"] == "problem"
    assert named(region.get(f"/drafts/{draft}"), FACT)

    assert _say(region, f"use {shown['code']}")["text"].startswith("Done:")
    assert named(region.get(f"/drafts/{draft}"), BETTER)
    assert _say(region, f"use {shown['code']}")["parts"][0]["tone"] == "problem"


def test_an_agent_may_look_and_pause_but_never_decide(region, model):  # noqa: F811
    draft, _item = _prepared(region, model)
    [shown] = [part for part in _say(region)["parts"] if part["type"] == "item"]
    by_agent = lambda text: agent_talk.reply(  # noqa: E731
        region.context, agent_talk.Say(text, by_agent=True)
    )
    for said in (f"use {shown['code']}", f"not useful {shown['code']}", "turn off", "resume"):
        assert by_agent(said)["text"] == agent_ready.PERSON_ONLY
    assert named(region.get(f"/drafts/{draft}"), FACT)
    assert "item" in _kinds(by_agent("what's ready?"))
    assert by_agent("pause")["text"].startswith("Paused")
    assert region.get("/prepared")["paused"] is True


def test_pause_resume_and_turning_off_say_what_is_true_now(region):  # noqa: F811
    assert "do not prepare work for you yet" in _say(region)["text"]
    assert "watching" in _say(region, "turn on")["text"]
    assert _say(region, "pause")["intent"] == "pause"
    assert "You paused me" in _say(region, "status")["text"]
    assert _say(region, "resume")["text"].startswith("Resumed. I am watching")
    assert "no longer prepare" in _say(region, "turn off")["text"]
    assert region.get("/prepared")["on"] is False


def test_a_question_is_answered_with_the_ordinary_answer(region, monkeypatch):  # noqa: F811
    asked: list[Any] = []
    monkeypatch.setattr(assistant, "answer", lambda _c, request: asked.append(request) or ANSWER)
    history = [{"question": "What is filewatch?", "answer": "A daemon."}]
    found = _say(region, "When does it restart?", history=history, conversation_id="c1")
    assert found["parts"] == [{"type": "answer", "answer": ANSWER}]
    assert "| Mon | 05:30 |" in found["text"]
    assert "[1] [Restarts](https://docs.example.com/r)" in found["text"]
    assert (asked[0].history, asked[0].conversation_id) == (history, "c1")

    handed = _say(region, "When does it restart?", answer=False)
    said = {"type": "question", "question": "When does it restart?"}
    assert handed["parts"] == [{**said, "session": handed["session"]}]
    assert len(asked) == 1


def test_a_task_said_in_words_comes_back_as_a_card_and_saves_nothing(region):  # noqa: F811
    region.context.config.agents = replace(region.context.config.agents, schedules_enabled=True)
    found = _say(region, ASK, tz="America/Chicago")
    [card] = found["parts"]
    assert (found["intent"], card["type"], card["ask"]) == ("schedule", "card", ASK)
    assert "8:00 AM, Chicago time" in found["text"]
    assert region.get("/schedules")["schedules"] == []
    bad = _say(region, "every 5 minutes, check the page")
    assert bad["parts"][0]["tone"] == "problem"
    saved = region.post(
        "/schedules", text=ASK, tz="America/Chicago", confirm=card["card"]["confirm"]
    )
    listed = _say(region, "my tasks")
    [task] = [part["task"] for part in listed["parts"] if part["type"] == "task"]
    assert task["id"] == saved["schedule"]["id"]
    assert "None of your scheduled tasks" in _say(region, "latest results")["text"]


def test_a_switched_off_install_says_so_and_still_answers(loaded_config, monkeypatch):
    monkeypatch.setattr(assistant, "answer", lambda *_a: ANSWER)
    context = PheasantTools(loaded_config).services
    say = lambda text="": agent_talk.reply(context, agent_talk.Say(text))  # noqa: E731
    assert "switched off in this install" in say()["text"]
    assert say("When does it restart?")["intent"] == "question"
    assert say(ASK)["intent"] == "question"
    assert "switched off" in say("my tasks")["text"]
    assert say("turn on")["parts"][0]["tone"] == "problem"
    for said in ("ready", "catch me up", "log", "findings", "limits", "help"):
        assert say(said)["text"], said


def test_the_log_says_what_was_left_out_and_why(region):  # noqa: F811
    wanted = prepared.Prepared(ME, "finding_look", "f-1", "1", "One title", "", "You asked")
    prepared.put(region.context, wanted, store.DIGEST)
    assert "One title" in _say(region, "catch me up")["text"]
    region.client.put("/agent/me", json={"on": True})
    region.post(
        "/artifacts",
        title="Restart time",
        markdown="At 03:00 [1].",
        citations=[{"index": 1, "source_id": "architecture-notes", "relative_path": "restarts.md"}],
    )
    _look(region)
    _change_the_page(region)
    _look(region)
    log = _say(region, "log")
    assert "log" in _kinds(log) and "Restart time" in log["text"]


def test_every_kind_of_part_has_a_text_form():
    diagram = {
        "kind": "flow",
        "title": "Restart",
        "nodes": [{"id": "a", "label": "Stop"}, {"id": "b", "label": "Start"}],
        "edges": [{"from": "a", "to": "b", "label": "then"}],
    }
    drawn = {**ANSWER, "visual": {"status": "ok", "diagram": diagram}}
    assert "- Stop → Start (then)" in as_text([{"type": "answer", "answer": drawn}])
    bars = {"kind": "chart", "title": "Cost", "nodes": [{"id": "a", "label": "May", "value": 4}]}
    drawn["visual"] = {"status": "ok", "diagram": bars}
    assert "- May: 4" in as_text([{"type": "answer", "answer": drawn}])
    drawn["visual"] = {"status": "declined", "diagram": bars}
    assert "May: 4" not in as_text([{"type": "answer", "answer": drawn}])
    assert set(TEXTS) == {
        *("text facts item log task card result finding answer question choices link".split()),
        *("action", "correction", "done", "sets"),
    }


def test_both_surfaces_give_the_same_reply(region):  # noqa: F811
    agent_settings.pause_person(region.context, ME, True)
    for said in ("", "status", "limits", "my tasks"):
        here = agent_talk.reply(region.context, agent_talk.Say(said, by_agent=True))
        there = _say(region, said)
        assert there.pop("timings").keys() == here.pop("timings").keys()
        assert bool(there.pop("session")) == bool(here.pop("session")) == bool(said)
        assert there == here
