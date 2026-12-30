# ruff: noqa: F811
from __future__ import annotations

import json
import threading
import time
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.assistant import request_reader as reader
from pheasant.persistence import agent_records, workspace_scope
from pheasant.services import action_sets, agent_actions, page_tabs, request_plan
from tests.test_agent_sessions import _call, region, shared  # noqa: F401
from tests.test_step_lists import lists  # noqa: F401

pytestmark = pytest.mark.module_database
PAGE = {"tab": "sources", "knowledge_base": "temp", "open": [{"kind": "source", "id": "handbook"}]}
PAUSE = {"do": "pause_source", "source": "handbook"}
READ = {"do": "sync_source", "source": "support"}


class Model:
    last_failure = None

    def __init__(self, *replies: Any, pause: threading.Event | None = None) -> None:
        self.replies, self.pause = list(replies), pause
        self.systems: list[str] = []
        self.ended = threading.Event()

    def try_complete(self, system: str, prompt: str, on_delta: Any = None, **_: Any) -> str | None:
        self.systems.append(system)
        said = json.dumps(self.replies.pop(0))
        if on_delta is not None:
            half = said.index("}, {") + 1 if "}, {" in said else len(said) // 2
            on_delta(said[:half])
            if self.pause is not None:
                self.pause.wait(5)
            on_delta(said[half:])
        self.ended.set()
        return said


@pytest.fixture
def fast(lists, monkeypatch):
    rules = lists["rules"]

    def use(model: Model, change: float = 0.9, **given: bool) -> dict[str, Any]:
        monkeypatch.setattr(request_plan, "_model", lambda *_: model)
        monkeypatch.setattr(reader, "weigh", lambda *_a, **_k: reader.Weighed(change))
        for name, value in given.items():
            setattr(rules, name, value)
        return lists

    before = rules.tab_actions_first, rules.first_step_early
    yield use
    rules.tab_actions_first, rules.first_step_early = before


def _talk(region: dict[str, Any], text: str, **more: Any) -> dict[str, Any]:
    body = {"text": text, "answer": False, "page": PAGE, **more}
    return _call(region, "POST", "/agent/talk", "dana", body)


def _stream(region: dict[str, Any], text: str, **more: Any) -> list[Any]:
    body = {"text": text, "answer": False, "page": PAGE, **more}
    events = []
    with region["client"].stream(
        "POST", "/agent/talk/stream", json=body, headers=region["dana"]
    ) as reply:
        assert reply.status_code == 200
        for line in reply.iter_lines():
            if line.startswith("data:"):
                events.append(json.loads(line[5:]))
    return events


def test_both_are_off_until_an_admin_switches_them_on(fast):
    model = Model({"kind": "do", "steps": [PAUSE]})
    region = fast(model)
    assert not region["rules"].tab_actions_first and not region["rules"].first_step_early
    assert "early" not in _talk(region, "pause this one please")
    [system] = model.systems
    assert "wiki.build" in system and '{"kind": "more"}' not in system


def test_the_open_tabs_actions_are_read_first_and_the_rest_when_none_fits(fast):
    model = Model({"kind": "do", "steps": [PAUSE]})
    region = fast(model, tab_actions_first=True)
    card = _talk(region, "stop reading this one for now")["parts"][0]
    assert card["title"] == "Pause syncing handbook"
    [system] = model.systems
    tab = page_tabs.tabs()[PAGE["tab"]].areas
    reads = request_plan.words.READS
    every = agent_actions.every()
    inside = [name for name, one in every.items() if one.area in tab]
    outside = [name for name, one in every.items() if one.area not in tab and name not in reads]
    assert all(f"- {name}: " in system for name in inside)
    assert not [name for name in outside if f"- {name}: " in system]
    whole = reader.system(request_plan.manage_more.described())
    assert len(system) < len(whole) * 0.7

    model = Model({"kind": "more"}, {"kind": "do", "steps": [PAUSE]})
    fast(model, tab_actions_first=True)
    assert _talk(region, "do the other thing")["parts"][0]["title"] == "Pause syncing handbook"
    assert len(model.systems) == 2 and '{"kind": "more"}' not in model.systems[1]


def test_an_action_from_another_tab_is_never_taken_from_the_short_list(fast):
    wrong = {"kind": "do", "steps": [{"do": "wiki.build"}]}
    model = Model(wrong, {"kind": "do", "steps": [PAUSE]})
    region = fast(model, tab_actions_first=True)
    assert _talk(region, "do the other thing")["parts"][0]["title"] == "Pause syncing handbook"
    assert len(model.systems) == 2


def test_the_first_step_shows_while_the_rest_is_planned(fast, monkeypatch):
    more = threading.Event()
    model = Model({"kind": "do", "steps": [PAUSE, READ]}, pause=more)
    region = fast(model, first_step_early=True)
    ended = []
    says = action_sets.step_says

    def told(step: Any) -> str:
        ended.append(model.ended.is_set())
        more.set()
        return says(step)

    monkeypatch.setattr(action_sets, "step_says", told)
    events = _stream(region, "pause this and read support again")
    assert [one["type"] for one in events] == ["step", "step", "reply"]
    assert ended[0] is False
    assert events[0]["n"] == 1 and "handbook" in events[0]["says"]
    assert "code" not in events[0]
    reply = events[-1]["reply"]
    assert reply["early"] is True and len(reply["parts"][0]["steps"]) == 2


def test_a_plan_that_is_read_again_tells_its_steps_from_the_first(fast):
    wrong = {"kind": "do", "steps": [PAUSE, {"do": "wiki.build"}]}
    model = Model(wrong, {"kind": "do", "steps": [READ, PAUSE]})
    region = fast(model, tab_actions_first=True, first_step_early=True)
    events = _stream(region, "read support again and pause this")
    assert [one.get("n") for one in events] == [1, 2, 1, 2, None]
    assert "support" in events[2]["says"]


def test_a_question_shows_no_step(fast):
    model = Model({"kind": "do", "steps": [PAUSE]})
    region = fast(model, change=0.0, first_step_early=True)
    events = _stream(region, "what does the handbook say about leave")
    assert [one["type"] for one in events] == ["reply"]
    assert events[0]["reply"]["intent"] == "question"


def test_a_stream_says_what_went_wrong_and_asks_for_the_same_right(fast):
    region = fast(Model())
    gone = {**PAGE, "open": [{"kind": "source", "id": "gone"}]}
    [event] = _stream(region, "pause it", page=gone)
    assert (event["type"], event["code"], event["status"]) == ("error", "PAGE_ITEM_NOT_FOUND", 404)
    nobody = region["client"].post("/agent/talk/stream", json={"text": "hello"})
    assert nobody.status_code == 401


def test_perf_2_each_request_keeps_how_long_each_part_took(fast):
    model = Model({"kind": "do", "steps": [PAUSE, READ]})
    region = fast(model)
    slow = model.try_complete

    def plan(*args: Any, **more: Any) -> str | None:
        time.sleep(0.05)
        return slow(*args, **more)

    model.try_complete = plan
    session = _talk(region, "pause this and read support again")["session"]
    with workspace_scope.system():
        [asked] = [
            one
            for one in agent_records.steps(region["state"], session)
            if (one["result"] or {}).get("took")
        ]
    took = asked["result"]["took"]
    assert {"judge", "plan", "names", "card", "total"} <= set(took)
    assert 50 <= took["plan"] <= took["total"]
