from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from pheasant.assistant import decisions, providers
from pheasant.assistant.decisions import Decider
from pheasant.assistant.providers import ProviderError
from pheasant.assistant.workflows import WorkflowRequest, racing_drafts
from pheasant.config.assistant_decisions import AssistantDecisionsSettings

pytest.importorskip("langgraph")

QUESTION = "What does the setting do?"


@pytest.fixture(autouse=True)
def _clean_circuit():
    decisions.reset_circuit()
    yield
    decisions.reset_circuit()


class _Writer:
    provider = "openai"
    model_id = "gpt-6-luna"
    api_key = "sk-test"
    base_url = None
    reasoning_effort = None

    def __init__(self, *scripts: Any) -> None:
        self.scripts = list(scripts)
        self.prompts: list[str] = []
        self.lock = threading.Lock()

    def with_reasoning_effort(self, effort):
        return self

    def complete(self, system, prompt, *, on_delta=None, **_):
        with self.lock:
            self.prompts.append(prompt)
            reply = self.scripts.pop(0)
        if callable(reply):
            reply = reply(on_delta)
        if isinstance(reply, Exception):
            raise reply
        providers.note_model_call(self.model_id)
        providers._record_usage(100, 10)
        if on_delta:
            on_delta(reply)
        return reply


def _wire(scores: dict[str, float]):
    asked: list[dict] = []

    def post(url, payload, headers, timeout):
        asked.append(payload)
        answer = str(payload["input"])
        found = {}
        for question in payload["questions"]:
            name = question["name"]
            if name == "sufficient":
                value = 0.97
            else:
                value = next((v for text, v in scores.items() if text in answer), 0.9)
            found[name] = value
        return {
            "answers": [
                {"name": name, "type": "predicate", "probability": value}
                for name, value in found.items()
            ],
            "usage": {"input_tokens": 5},
        }

    post.asked = asked
    return post


def _run(monkeypatch, writer, scores, *, files: int = 8, on_draft=None, **options: Any):
    from pheasant.assistant.retrieval import PheasantRetriever
    from pheasant.assistant.workflows.agentic import AgenticWorkflow

    wire = _wire(scores)
    monkeypatch.setattr(providers, "_http_json", wire)
    hits = [
        {
            "chunk_id": f"chunk:{n}",
            "artifact_id": f"file:docs:{n}.md:branch=main",
            "relative_path": f"{n}.md",
            "title": f"{n}.md",
            "text": f"passage number {n}",
            "score": 1.0 / (n + 1),
            "source_id": "docs",
        }
        for n in range(1, files + 1)
    ]

    class Search:
        def search_context(self, *_args, **_kwargs):
            return {"results": hits}

    request = WorkflowRequest(
        question=QUESTION,
        options={
            "staged_retrieval": True,
            "combine_grade_and_answer": True,
            "retrieval_modes": ["hybrid"],
            "expand_graph": False,
            "max_rounds": 1,
            "depth": "short",
            "drafts": 2,
            **options,
        },
        decider=Decider(api_key="sk-test"),
    )
    request.on_draft = on_draft
    retriever = PheasantRetriever(search=Search(), knowledge_base="kb", graph=None, state=None)
    return AgenticWorkflow().run(request, retriever, writer), wire


def _judged(wire) -> int:
    return sum(any(q["name"] == "grounded" for q in one["questions"]) for one in wire.asked)


def test_one_draft_is_the_default_and_unknown_requests_keep_it(monkeypatch) -> None:
    assert AssistantDecisionsSettings().drafts == 1
    for asked in (None, 0, 9, True, "2"):
        writer = _Writer("Plain answer [1].")
        result, _ = _run(monkeypatch, writer, {}, drafts=asked)
        assert len(writer.prompts) == 1
        assert "drafts" not in result.decisions


def test_the_first_accepted_draft_answers_without_waiting_for_the_slow_one(monkeypatch) -> None:
    release = threading.Event()

    def slow(_):
        release.wait(20)
        return "Slow answer [1]."

    writer = _Writer(slow, "Quick answer [1].")
    started = time.perf_counter()
    try:
        result, wire = _run(monkeypatch, writer, {})
        assert time.perf_counter() - started < 10
    finally:
        release.set()
    assert result.answer == "Quick answer [1]."
    assert _judged(wire) == 1, "the winner's judgement is used, not asked again"
    written = next(step for step in result.steps if step.name == "synthesize")
    assert "still being written" in written.detail
    assert written.input_tokens == 105
    assert result.decisions["accepted"] is True
    assert [one["gate"] for one in result.decisions["calls"]] == [
        "sufficiency",
        "drafts",
        "accept",
    ]


def test_an_accepted_draft_saves_the_rewrite_a_rejected_one_would_have_cost(monkeypatch) -> None:
    writer = _Writer("Wrong answer [1].", "Right answer [1].")
    result, _ = _run(monkeypatch, writer, {"Wrong answer": 0.05})
    assert result.answer == "Right answer [1]."
    assert len(writer.prompts) == 2
    assert result.decisions["repairs"] == 0


def test_two_rejected_drafts_rewrite_the_better_one_once(monkeypatch) -> None:
    writer = _Writer("Bad answer [1].", "Poor answer [1].", "Rewritten answer [1].")
    result, _ = _run(monkeypatch, writer, {"Bad answer": 0.05, "Poor answer": 0.3})
    assert result.answer == "Rewritten answer [1]."
    assert len(writer.prompts) == 3
    assert result.decisions["repairs"] == 1
    kept = next(one for one in result.decisions["calls"] if one["gate"] == "accept")
    assert kept["grounded"] == 0.3


def test_one_failed_draft_leaves_the_other_and_two_fall_back(monkeypatch) -> None:
    result, _ = _run(monkeypatch, _Writer(ProviderError("busy"), "Kept answer [1]."), {})
    assert result.answer == "Kept answer [1]." and result.mode == "llm"
    result, _ = _run(monkeypatch, _Writer(ProviderError("busy"), ProviderError("busy")), {})
    assert result.mode == "extractive"


def test_split_drafts_share_the_top_passages_and_cannot_cite_what_they_were_not_shown(
    monkeypatch,
) -> None:
    both = threading.Barrier(2, timeout=20)

    def together(_):
        both.wait()
        return "An answer [1][4][5]."

    writer = _Writer(together, together)
    result, _ = _run(monkeypatch, writer, {}, draft_passages="split")
    shown = [{n for n in range(1, 9) if f"\n[{n}] {n}.md" in prompt} for prompt in writer.prompts]
    assert shown[0] & shown[1] == {1, 2, 3}
    assert shown[0] | shown[1] == set(range(1, 9))
    assert result.answer in {"An answer [1][4].", "An answer [1][5]."}


def test_few_passages_are_never_split() -> None:
    few = [{"index": n} for n in range(1, racing_drafts.FEWEST_TO_SPLIT)]
    assert racing_drafts.shares(few, 2, "split") == [few, few]


def test_only_one_draft_is_ever_shown_and_none_after_the_answer(monkeypatch) -> None:
    spoken, quick = threading.Event(), threading.Event()
    shown: list[str] = []

    def first(on_delta):
        on_delta("first ")
        spoken.set()
        quick.wait(20)
        return "first then more [1]."

    def second(on_delta):
        spoken.wait(20)
        return "second [1]."

    try:
        result, _ = _run(monkeypatch, _Writer(first, second), {}, on_draft=shown.append)
        before = list(shown)
    finally:
        quick.set()
    time.sleep(0.2)
    assert result.answer == "second [1]."
    assert before == ["first "] and shown == before


def test_brief_drafts_ask_for_a_short_answer_only_when_on(monkeypatch) -> None:
    for on in (False, True):
        writer = _Writer("Short [1].")
        _run(monkeypatch, writer, {}, drafts=1, brief_drafts=on)
        assert ("at most 120 words" in writer.prompts[0]) is on


def test_the_settings_refuse_nonsense() -> None:
    for wrong in ({"drafts": 0}, {"drafts": 3}, {"draft_passages": "half"}):
        with pytest.raises(ValueError):
            AssistantDecisionsSettings(**wrong)
