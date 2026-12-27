from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from pheasant import foundry
from pheasant.assistant import decisions
from pheasant.assistant.decisions import Decider, DecisionResult, Predicate
from pheasant.assistant.workflows import decision_gates as gates
from pheasant.config import model_abilities
from pheasant.config.assistant_decisions import AssistantDecisionsSettings
from pheasant.config.schema import PheasantConfig, TranscriberSettings
from pheasant.ingestion import transcriber as transcriber_module
from pheasant.search import embedding_client
from pheasant.search.vector_store import VectorSearcher
from pheasant.sync.fingerprint import embedding_fingerprint

RESOURCE = "https://contoso.services.ai.azure.com"


def _embedding_requests(monkeypatch: Any) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    def transport(request: Any, timeout: float) -> bytes:
        body = json.loads(request.data)
        seen.append(body)
        rows = [{"index": i, "embedding": [1.0, 0.0]} for i, _ in enumerate(body["input"])]
        return json.dumps({"data": rows, "usage": {"total_tokens": 3}}).encode()

    monkeypatch.setattr(embedding_client, "_transport", transport)
    return seen


def test_voyage_gets_its_own_size_field_and_tells_queries_from_documents(monkeypatch: Any) -> None:
    seen = _embedding_requests(monkeypatch)
    embedder = embedding_client.OpenAISpecEmbedder(
        "https://api.voyageai.com/v1", "voyage-4-lite", dimensions=1024
    )
    embedder.embed(["a page"])
    VectorSearcher(embedder, None, None).embed_queries(["a question"])  # type: ignore[arg-type]
    assert seen == [
        {
            "model": "voyage-4-lite",
            "input": ["a page"],
            "output_dimension": 1024,
            "input_type": "document",
        },
        {
            "model": "voyage-4-lite",
            "input": ["a question"],
            "output_dimension": 1024,
            "input_type": "query",
        },
    ]


def test_an_openai_embedding_request_is_unchanged(monkeypatch: Any) -> None:
    seen = _embedding_requests(monkeypatch)
    embedder = embedding_client.OpenAISpecEmbedder(
        f"{RESOURCE}/openai/v1", "text-embedding-3-small", dimensions=1536
    )
    embedder.embed(["x"])
    embedder.embed_queries(["x"])
    assert seen == [{"model": "text-embedding-3-small", "input": ["x"], "dimensions": 1536}] * 2


def test_only_a_labelled_model_moves_the_embedding_fingerprint(monkeypatch: Any) -> None:
    config = PheasantConfig()
    config.search.embeddings = replace(config.search.embeddings, enabled=True)
    plain = embedding_fingerprint(config)
    config.search.embeddings.model = "voyage-4-lite"
    labelled = embedding_fingerprint(config)
    monkeypatch.setattr(model_abilities, "_EMBEDDING_FAMILIES", ())
    assert embedding_fingerprint(config) != labelled
    config.search.embeddings.model = "text-embedding-3-small"
    assert embedding_fingerprint(config) == plain


def test_a_model_nobody_listed_gets_a_plain_request() -> None:
    assert model_abilities.chat("gpt-6.2-sol") == model_abilities.ChatAbilities()
    assert model_abilities.chat(None).reasoning_efforts == frozenset()
    assert model_abilities.chat("gpt-6-luna").default_effort == "medium"
    assert not model_abilities.embedding(None).labelled


@pytest.mark.parametrize(
    ("base", "url"),
    [
        ("https://api.openai.com/v1", "https://api.openai.com/v1/audio/transcriptions"),
        (
            RESOURCE,
            f"{RESOURCE}/openai/deployments/gpt-transcribe/audio/transcriptions"
            f"?api-version={foundry.TRANSCRIPTION_API_VERSION}",
        ),
    ],
)
def test_transcription_goes_to_the_route_that_serves_it(
    monkeypatch: Any, base: str, url: str
) -> None:
    seen: list[Any] = []

    class _Answer:
        def __enter__(self) -> _Answer:
            return self

        def __exit__(self, *exc: Any) -> None:
            return None

        def read(self) -> bytes:
            return b'{"text": "hello"}'

    def fake(request: Any, timeout: float) -> _Answer:
        seen.append(request)
        return _Answer()

    monkeypatch.setattr(transcriber_module, "urlopen", fake)
    monkeypatch.setattr(transcriber_module, "secret", lambda name: "k")
    settings = TranscriberSettings(provider="openai-spec", base_url=base)
    assert transcriber_module.build_transcriber(settings).transcribe(b"RIFF", "a.wav") == "hello"
    assert seen[0].full_url == url
    assert b"gpt-transcribe" in seen[0].data


def _judge(monkeypatch: Any, answers: dict[str, float | None], **bars: Any) -> tuple[dict, list]:
    intent = bars.pop("intent", "knowledge")
    asked: list[list[str]] = []
    decider = Decider(api_key="k", **{"accept_threshold": 0.2, "citation_threshold": 0.1, **bars})

    def decide(self: Decider, state: Any, questions: list[dict[str, Any]]) -> DecisionResult:
        asked.append([q["name"] for q in questions])
        given = {
            q["name"]: Predicate(q["name"], answers[q["name"]])
            for q in questions
            if answers.get(q["name"]) is not None
        }
        return DecisionResult(answers=given, seconds=0.1)

    monkeypatch.setattr(Decider, "decide", decide)
    state = {
        "question": "When?",
        "answer": "On Monday [1]. In Oslo [3].",
        "answer_mode": "llm",
        "citations": [
            {"index": n, "title": f"d{n}", "snippet": "s", "used": n != 2} for n in (1, 2, 3)
        ],
        "intent": intent,
    }
    return gates._judge_answer(state, {"decider": decider, "llm": object()}), asked


def test_each_citation_is_judged_on_its_own_passage(monkeypatch: Any) -> None:
    good = {"grounded": 0.9, "responsive": 0.9, "cited_1": 0.8, "cited_3": 0.4}
    update, asked = _judge(monkeypatch, good)
    assert asked == [["grounded", "responsive", "cited_1", "cited_3"]]
    assert update["acceptance"]["accepted"] is True
    assert update["decision_log"][-1]["citations"] == {"1": 0.8, "3": 0.4}


def test_one_miscited_passage_rejects_the_answer_and_is_named(monkeypatch: Any) -> None:
    update, _ = _judge(
        monkeypatch, {"grounded": 0.9, "responsive": 0.9, "cited_1": 0.8, "cited_3": 0.02}
    )
    assert update["repair_pending"] is True
    assert update["repair_reason"] == "to cite [3] for something it does not state"
    assert "not stated by its own passage: [3]" in update["steps"][-1].detail


def test_a_refused_citation_question_judges_nothing(monkeypatch: Any) -> None:
    update, _ = _judge(
        monkeypatch, {"grounded": 0.9, "responsive": 0.9, "cited_1": 0.8, "cited_3": None}
    )
    assert "acceptance" not in update
    assert "not judged" in update["steps"][-1].detail


def test_citation_questions_are_opt_in(monkeypatch: Any) -> None:
    _, asked = _judge(monkeypatch, {"grounded": 0.9, "responsive": 0.9}, citation_threshold=None)
    assert asked == [["grounded", "responsive"]]
    decider = Decider(api_key="k", citation_threshold=0.1)
    composed = gates.acceptance_questions(decider, "a [1]", [1], compose=True)
    assert [q["name"] for q in composed] == ["grounded", "responsive"]


def test_a_low_accept_bar_does_not_withdraw_an_evidence_gap(monkeypatch: Any) -> None:
    judged = {
        "acceptance": {"accepted": True},
        "_settled": 0.3,
        "steps": [],
    }
    monkeypatch.setattr(gates, "_judge_answer", lambda state, ctx: dict(judged))
    state = {
        "pending_gap": "the date is missing",
        "answer": "a [1]",
        "citations": [{"used": True, "index": 1}],
    }
    decider = Decider(api_key="k", accept_threshold=0.2)
    assert "Evidence gap" in gates.accept_node(state, {"decider": decider})["answer"]


def test_the_citation_bar_is_validated_and_reaches_the_judge() -> None:
    from types import SimpleNamespace

    with pytest.raises(ValueError, match="citation_threshold"):
        AssistantDecisionsSettings(citation_threshold=1.5)
    settings = SimpleNamespace(
        enabled=True,
        decisions=AssistantDecisionsSettings(api_key_env="K", citation_threshold=0.1),
    )
    decider = decisions.resolve_decider(settings, None, {"K": "k"})
    assert decider is not None and decider.citation_threshold == 0.1


RETIRED = ("whisper-1", "gpt-4o-mini", "gemini-2.5-flash", "gpt-6-sol")


def test_no_shipped_default_names_a_retired_model() -> None:
    root = Path(__file__).resolve().parents[1]
    files = [
        root / "pheasant.example.yaml",
        *(root / "deploy" / "compose").rglob("*.yaml"),
        *(root / "deploy" / "compose").rglob("*.json"),
        *(root / "src" / "pheasant").rglob("*.py"),
    ]
    found = [
        f"{path.relative_to(root)}: {name}"
        for path in files
        for name in RETIRED
        if name in path.read_text("utf-8")
    ]
    assert found == []
