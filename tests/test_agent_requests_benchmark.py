from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from pheasant.assistant import request_reader as reader
from pheasant.evaluation import agent_requests
from pheasant.services import manage_more, page_tabs

CASES = agent_requests.read(Path("benchmarks/agent-requests.jsonl"))


class Knows:
    last_failure = None

    def __init__(self, spoil: str = "") -> None:
        self.spoil = spoil
        self.by_text = {one.text: one for one in CASES}

    def try_complete(self, system: str, prompt: str, on_delta: Any = None, **_: Any) -> str:
        case = self.by_text[prompt.rpartition("MESSAGE:\n")[2]]
        steps = [dict(one) for one in case.steps]
        if '{"kind": "more"}' in system and any(f"- {one['do']}: " not in system for one in steps):
            return json.dumps({"kind": "more"})
        if case.text == self.spoil:
            steps = steps[:1]
        said: dict[str, Any] = {"kind": case.kind}
        if case.kind == reader.DO:
            said["steps"] = steps
        if case.kind == reader.LOOK:
            said["look"] = [{"lookup": "sources"}]
        text = json.dumps(said)
        on_delta(text)
        return text


def test_the_set_has_120_requests_and_40_hold_several_steps():
    assert len(CASES) == 120 and sum(len(one.steps) > 1 for one in CASES) == 40
    known = {**reader.OPERATIONS, **manage_more.described()}
    for case in CASES:
        assert case.tab in page_tabs.tabs() and case.page.tab.name == case.tab
        for step in case.steps:
            assert not [key for key in step if key != "do" and key not in known[step["do"]][1]]
    assert len(Counter(one.tab for one in CASES)) >= 12


def test_a_perfect_model_scores_every_request_right_both_ways():
    changes = [one for one in CASES if one.kind != reader.LOOK]
    for way in agent_requests.WAYS:
        found = agent_requests.summary(agent_requests.run(changes, Knows(), way, 4))
        assert found["wrong"] == [] and found["several_steps_right"] == "40/40"
        assert found["several_steps_first_step_ms"] is not None
    assert found["asked_twice"] > 5


def test_a_missing_step_is_wrong_and_named():
    spoiled = next(one.text for one in CASES if len(one.steps) > 1)
    changes = [one for one in CASES if one.steps]
    scored = agent_requests.run(changes, Knows(spoiled), agent_requests.WHOLE, 4)
    found = agent_requests.summary(scored)
    assert [one["said"] for one in found["wrong"]] == [spoiled]
    told = agent_requests.markdown({"requests": len(changes), "ways": {"every action": found}})
    assert f"- {spoiled}: " in told and "39/40" in told
