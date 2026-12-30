from __future__ import annotations

import json
from typing import Any

import pytest

from pheasant.assistant import decisions
from pheasant.assistant import request_reader as reader
from pheasant.services import request_plan
from tests.test_knowledge_gaps import _region


class Model:
    last_failure = None

    def __init__(self) -> None:
        self.replies: list[Any] = []
        self.asked: list[str] = []

    def try_complete(self, system: str, prompt: str, **_: Any) -> str | None:
        self.asked.append(prompt)
        reply = self.replies.pop(0) if self.replies else None
        return reply if reply is None or isinstance(reply, str) else json.dumps(reply)


@pytest.fixture
def region(tmp_path, monkeypatch):
    held = _region(tmp_path)
    held["model"] = Model()
    monkeypatch.setattr(request_plan, "_model", lambda *_: held["model"])
    monkeypatch.setattr(request_plan, "_decider", lambda *_: None)
    return held


def _say(region: dict[str, Any], text: str, *replies: Any, **more: Any) -> dict[str, Any]:
    region["model"].replies = list(replies)
    body = {"text": text, "answer": False, **more}
    reply = region["client"].post("/agent/talk", json=body)
    assert reply.status_code == 200, reply.text
    return reply.json()


def _do(region: dict[str, Any], card: dict[str, Any], everything: bool = False) -> dict[str, Any]:
    body = {key: card.get(key) or [] for key in ("action", "code", "then")}
    body["conversation_id"] = card["session"]
    reply = region["client"].post("/agent/actions", json={**body, "everything": everything})
    assert reply.status_code == 200, reply.text
    return reply.json()


def _names(region: dict[str, Any]) -> dict[str, str]:
    held = region["client"].get("/knowledge-bases").json()["knowledge_bases"]
    return {one["id"]: one["lifecycle"] for one in held}


MADE = {"do": "create", "name": "Q3 launch", "visibility": "owner"}


def test_one_message_becomes_several_steps_that_each_show_what_they_do(region):
    plan = {
        "kind": "do",
        "steps": [
            MADE,
            {"do": "copy_source", "source": "docs", "kb": "Q3 launch"},
            {"do": "keep", "kb": "Q3 launch", "days": "30"},
        ],
    }
    said = "We need somewhere private for Q3 with a copy of docs, only for a month"
    [card] = _say(region, said, plan)["parts"]
    assert card["title"] == "Create a knowledge base" and len(card["then"]) == 2
    assert "docs" in region["model"].asked[0] and "(open now)" in region["model"].asked[0]
    assert "q3-launch" not in _names(region)

    done = _do(region, card)
    [keep] = done["parts"]
    assert _names(region)["q3-launch"] == "active"
    assert keep["title"] == "Keep Q3 launch" and keep["then_says"] == ["Copy docs"]
    [copy] = _do(region, keep)["parts"]
    assert copy["title"] == "Copy docs" and copy["warnings"] and "then" not in copy
    for left in _do(region, copy)["parts"]:
        assert left["code"] is None and all(one["pressed"] for one in left["steps"])


def test_doing_all_stops_before_a_step_that_carries_a_warning(region):
    steps = [
        MADE,
        {"do": "set_description", "kb": "Q3 launch", "description": "For the launch"},
        {"do": "remove", "kb": "Q3 launch"},
    ]
    [card] = _say(region, "@agent do these for me", {"kind": "do", "steps": steps})["parts"]
    done = _do(region, card, everything=True)
    [remove] = done["parts"]
    assert remove["danger"] and "is changed" in done["says"]
    assert _names(region)["q3-launch"] == "active"


def test_changed_later_steps_are_refused(region):
    steps = [MADE, {"do": "keep", "kb": "Q3 launch"}]
    [card] = _say(region, "set up Q3, for good", {"kind": "do", "steps": steps})["parts"]
    body = {"action": card["action"], "code": card["code"], "then": [{"do": "remove", "kb": "x"}]}
    body["conversation_id"] = card["session"]
    assert region["client"].post("/agent/actions", json=body).status_code == 409
    body["then"] = [{"do": "drop_table"}]
    assert region["client"].post("/agent/actions", json=body).status_code == 422
    assert "q3-launch" not in _names(region)


def test_a_name_that_is_not_there_is_said_and_the_clear_steps_are_kept(region):
    steps = [MADE, {"do": "archive", "kb": "Moon base"}]
    [card] = _say(region, "make Q3, put Moon base away", {"kind": "do", "steps": steps})["parts"]
    made, unclear = card["steps"]
    assert made["state"] == "ready" and unclear["state"] == "unclear"
    assert "Moon base" in unclear["problem"] and "then" not in card
    alone = {"kind": "do", "steps": steps[1:]}
    [part] = _say(region, "put Moon base away", alone)["parts"]
    assert part["tone"] == "problem" and "Moon base" in part["text"]


def test_an_unclear_request_is_asked_about_and_the_reply_is_understood(region):
    offered = ["Sync the source docs", "Sync the source [exact name]"]
    reply = _say(region, "refresh it, please", {"kind": "ask", "ask": "Which?", "options": offered})
    [option] = reply["parts"][1]["options"]
    assert reply["intent"] == "ask" and option["say"] == offered[0]
    recent = [{"said": "refresh it, please", "replied": "Which one?", "asked": True}]
    plan = {"kind": "do", "steps": [{"do": "sync_source", "source": "docs"}]}
    [card] = _say(region, "the first", plan, recent=recent)["parts"]
    assert card["title"] == "Sync docs now"
    assert "Which one?" in region["model"].asked[-1]


def test_questions_cost_no_reading_and_the_agent_key_always_does(region):
    assert _say(region, "How do I delete a branch in git?")["intent"] == "question"
    assert _say(region, "The refund policy for teams")["intent"] == "question"
    assert region["model"].asked == []
    plan = {"kind": "do", "steps": [{"do": "pause_source", "source": "docs"}]}
    [card] = _say(region, "@agent docs should rest a while", plan)["parts"]
    assert card["title"] == "Pause syncing docs"
    reply = _say(region, "@agent which port does it use?", {"kind": "question"})
    said = {"type": "question", "question": "which port does it use?"}
    assert reply["parts"] == [{**said, "session": reply["session"]}]


@pytest.mark.parametrize("reply", [None, "sorry", {"kind": "do", "steps": [{"do": "format_disk"}]}])
def test_a_reply_that_cannot_be_used_falls_back_to_the_known_phrases(region, reply):
    said = _say(region, "please pause docs, then tell the team", reply)
    assert said["intent"] == "question"
    [card] = _say(region, "pause docs", reply)["parts"]
    assert card["title"] == "Pause syncing docs"


def test_a_correction_in_any_words_opens_the_correction_card(region):
    previous = {"question": "Which port?", "answer": "Port 8765 [1]"}
    fixed = {"kind": "correct", "correct": "The web interface uses port 9911."}
    said = "Hm, since last spring the port has changed, 9911 it is"
    [draft] = _say(region, said, fixed, previous=previous)["parts"]
    assert (draft["type"], draft["correct"]) == ("correction", fixed["correct"])
    assert draft["question"] == "Which port?"


def test_documents_are_taken_out_and_brought_back(region):
    client = region["client"]
    plan = {"kind": "do", "steps": [{"do": "remove_documents", "documents": ["search.md"]}]}
    [card] = _say(region, "nobody needs the search page, take it out", plan)["parts"]
    assert "search.md" in str(card["rows"])
    _do(region, card)
    found = client.get("/documents/archived").json()
    assert "guide/search.md" in json.dumps(found)
    plan["steps"][0]["do"] = "restore_documents"
    [card] = _say(region, "bring back the search page, sorry", plan)["parts"]
    _do(region, card)
    assert "guide/search.md" not in json.dumps(client.get("/documents/archived").json())
    plan["steps"][0]["documents"] = ["nothing.md"]
    assert _say(region, "bring back nothing.md, please", plan)["parts"][0]["tone"] == "problem"


def test_a_name_that_ends_in_kb_is_found_with_and_without_it(region):
    make = {"do": "create", "name": "Team KB"}
    [card] = _say(region, "make a team space, please", {"kind": "do", "steps": [make]})["parts"]
    _do(region, card)
    for named in ("team-kb", "Team KB", "the Team KB knowledge base".removeprefix("the ")):
        steps = [{"do": "archive", "kb": named}]
        [card] = _say(region, "that one, away", {"kind": "do", "steps": steps}, recent=ASKED)[
            "parts"
        ]
        assert card["action"]["knowledge_base"] == "team-kb"


ASKED = [{"said": "archive", "replied": "Which one?", "asked": True}]


class Judge:
    def __init__(self, likely: float | None) -> None:
        self.likely = likely

    def with_deadline(self, _deadline: float) -> Judge:
        return self

    def decide(self, _said: str, _questions: Any) -> Any:
        if self.likely is None:
            raise decisions.DecisionUnavailable("down")
        predicate = decisions.Predicate("wants_change", self.likely)
        return decisions.DecisionResult({"wants_change": predicate}, 0.1)


def test_a_judge_decides_what_is_worth_reading_and_words_do_without_one():
    said = "The marketing site is no longer ours"
    assert reader.likely(said, "", Judge(0.02)) >= reader.LIKELY
    assert reader.likely("Remove Q3", "", Judge(0.001)) < reader.LIKELY
    assert reader.LIKELY <= reader.likely("Remove Q3", "", Judge(None)) < reader.CLEARLY
    assert reader.likely(said, "", None) == 0
    assert reader.likely("What did the team remove", "", Judge(0.9)) == 0


def test_a_clear_request_the_model_did_not_read_is_not_answered_as_a_question(region, monkeypatch):
    monkeypatch.setattr(request_plan, "_decider", lambda *_: Judge(0.98))
    reply = _say(region, "Set up a space and later put it away", None)
    assert reply["intent"] == "ask" and "Nothing is changed" in reply["text"]
    [card] = _say(region, "pause docs", None)["parts"]
    assert card["title"] == "Pause syncing docs"
