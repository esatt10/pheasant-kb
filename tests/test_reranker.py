from __future__ import annotations

import io
import json
from types import SimpleNamespace
from typing import Any
from urllib.error import HTTPError

import pytest

from pheasant.assistant import reranking
from pheasant.assistant.retrieval import PheasantRetriever
from pheasant.config.assistant_reranker import AssistantRerankerSettings
from pheasant.config.schema import PheasantConfig
from pheasant.security import destinations
from pheasant.telemetry import usage

RESOURCE = "https://contoso.services.ai.azure.com"


@pytest.fixture(autouse=True)
def _circuit() -> Any:
    reranking.reset_circuit()
    yield
    reranking.reset_circuit()


def _config(**reranker: Any) -> PheasantConfig:
    config = PheasantConfig()
    config.assistant.reranker = AssistantRerankerSettings(
        mode="auto",
        **{
            "model": "cohere-rerank-v5-fast",
            "base_url": RESOURCE,
            "api_key_env": "RERANK_TEST_KEY",
            **reranker,
        },
    )
    return config


class _Search:
    vector = None

    def __init__(self, count: int = 60) -> None:
        self.count = count
        self.limits: list[int] = []

    def search_context(self, kb: str, query: str, mode: str, limit: int, *_: Any, **__: Any) -> Any:
        self.limits.append(limit)
        return {
            "results": [
                {
                    "node_id": f"n{i}",
                    "chunk_id": f"c{i}",
                    "title": f"doc {i}",
                    "score": 1 / (60 + i),
                    "chunks": [{"text_preview": f"{query} {i}"}],
                }
                for i in range(min(limit, self.count))
            ]
        }


class _State:
    def rows(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        if "FROM chunks WHERE id IN" not in sql:
            return []
        return [{"id": key, "text": f"whole text of {key} " * 100} for key in params]


def _retriever(config: PheasantConfig, search: _Search) -> PheasantRetriever:
    return PheasantRetriever(
        search=search, knowledge_base="kb", state=_State(), config=config, annotate_okf=False
    )


def _answering(monkeypatch: Any, reply: Any = None) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    monkeypatch.setenv("RERANK_TEST_KEY", "k")

    def send(request: Any, timeout: float) -> bytes:
        body = json.loads(request.data)
        headers = {name.lower(): value for name, value in request.header_items()}
        seen.append({"url": request.full_url, "headers": headers, "timeout": timeout, **body})
        if isinstance(reply, Exception):
            raise reply
        places = reversed(range(len(body["documents"])))
        rows = [{"index": i, "relevance_score": 0.5} for i in places]
        return json.dumps({"results": rows, "meta": {"billed_units": {"input_tokens": 7}}}).encode()

    monkeypatch.setattr(reranking, "send", send)
    return seen


def test_an_answers_search_is_reranked_over_a_wider_pool(monkeypatch: Any) -> None:
    seen = _answering(monkeypatch)
    counted: list[Any] = []
    monkeypatch.setattr(reranking.METER, "model_call", lambda *a: counted.append(a))
    search, timings = _Search(), []
    found = _retriever(_config(), search).multi_search(
        ["q"], modes=["hybrid"], limit=10, on_fanout=timings.append
    )
    assert search.limits == [20]
    assert [p.chunk_id for p in found] == [f"c{i}" for i in range(19, 9, -1)]
    assert found[0].score == pytest.approx(1 / 60)
    call = seen[0]
    assert call["url"] == f"{RESOURCE}/providers/cohere/v2/rerank"
    assert call["headers"]["api-key"] == "k"
    assert (call["model"], call["query"], call["top_n"]) == ("cohere-rerank-v5-fast", "q", 20)
    assert call["documents"][0].startswith("doc 0\nwhole text of c0")
    assert max(len(text) for text in call["documents"]) <= 4000
    assert counted == [(usage.RERANK, "cohere-rerank-v5-fast", 7)]
    assert [t["passages"] for t in timings if t["phase"] == "rerank"] == [20]


@pytest.mark.parametrize("failure", [TimeoutError("late"), ValueError("bad reply")])
def test_a_failed_call_keeps_the_fused_order(monkeypatch: Any, failure: Exception) -> None:
    _answering(monkeypatch, failure)
    timings: list[dict[str, Any]] = []
    found = _retriever(_config(), _Search()).multi_search(["q"], limit=10, on_fanout=timings.append)
    assert [p.chunk_id for p in found] == [f"c{i}" for i in range(10)]
    assert [t["error_type"] for t in timings if t.get("failed")] == [type(failure).__name__]


def test_a_missing_deployment_is_asked_once(monkeypatch: Any) -> None:
    gone = HTTPError(RESOURCE, 404, "DeploymentNotFound", {}, io.BytesIO(b""))  # type: ignore[arg-type]
    seen = _answering(monkeypatch, gone)
    retriever = _retriever(_config(), search := _Search())
    retriever.multi_search(["first"], limit=10)
    retriever.multi_search(["second"], limit=10)
    assert len(seen) == 1
    assert search.limits == [20, 10]


def test_each_query_is_reranked_on_its_own_words(monkeypatch: Any) -> None:
    seen = _answering(monkeypatch)
    _retriever(_config(), _Search()).multi_search(["a", "b"], modes=["text", "graph"], limit=5)
    assert sorted(call["query"] for call in seen) == ["a", "b"]
    assert all(len(call["documents"]) == 10 for call in seen)


@pytest.mark.parametrize(("candidates", "sent"), [(20, 20), (2, 20), (60, 60)])
def test_reranking_shares_its_pool_and_never_loses_passages(
    monkeypatch: Any, candidates: int, sent: int
) -> None:
    seen = _answering(monkeypatch)
    search = _Search(100)
    plain = search.search_context

    def apart(kb: str, query: str, mode: str, limit: int, *a: Any, **k: Any) -> Any:
        found = plain(kb, query, mode, limit)
        for hit in found["results"]:
            hit["node_id"], hit["chunk_id"] = (
                f"{mode}-{hit['node_id']}",
                f"{mode}-{hit['chunk_id']}",
            )
        return found

    search.search_context = apart  # type: ignore[method-assign]
    found = _retriever(_config(candidates=candidates), search).multi_search(
        ["q"], modes=["text", "vector"], limit=10
    )
    assert search.limits == [max(10, candidates // 2)] * 2
    assert len(seen[0]["documents"]) == sent
    assert len(found) == 20


@pytest.mark.parametrize(
    ("queries", "label"), [([str(i) for i in range(5)], "query"), (["q"], "prior question")]
)
def test_wide_fanouts_and_the_prior_question_are_left_alone(
    monkeypatch: Any, queries: list[str], label: str
) -> None:
    seen = _answering(monkeypatch)
    search = _Search()
    _retriever(_config(), search).multi_search(queries, limit=10, query_label=label)
    assert seen == []
    assert set(search.limits) == {10}


def test_an_attached_file_stays_first(monkeypatch: Any) -> None:
    seen = _answering(monkeypatch)
    retriever = _retriever(_config(), _Search(3))
    attached = retriever._passage(
        {"node_id": "mine", "title": "mine.pdf", "origin": "attachment", "score": 9.0}, "hybrid"
    )
    retriever._with_attachments = lambda q, m, n, found: [attached, *found]  # type: ignore[method-assign]
    found = retriever.multi_search(["q"], limit=2)
    assert [p.node_id for p in found] == ["mine", "n2", "n1"]
    assert len(seen[0]["documents"]) == 3


def test_voyage_is_asked_in_its_own_format(monkeypatch: Any) -> None:
    seen: list[dict[str, Any]] = []
    monkeypatch.setenv("VOYAGE_API_KEY", "v")

    def send(request: Any, timeout: float) -> bytes:
        body = json.loads(request.data)
        seen.append({"url": request.full_url, "auth": request.get_header("Authorization"), **body})
        rows = [{"index": i, "relevance_score": 0.5} for i in (2, 0, 1)]
        return json.dumps({"data": rows, "usage": {"total_tokens": 9}}).encode()

    counted: list[Any] = []
    monkeypatch.setattr(reranking, "send", send)
    monkeypatch.setattr(reranking.METER, "model_call", lambda *a: counted.append(a))
    config = PheasantConfig()
    config.assistant.reranker = AssistantRerankerSettings(mode="auto")
    found = _retriever(config, _Search(3)).multi_search(["q"], limit=10)
    assert [p.chunk_id for p in found] == ["c2", "c0", "c1"]
    assert seen[0]["url"] == "https://api.voyageai.com/v1/rerank"
    assert (seen[0]["auth"], seen[0]["model"], seen[0]["top_k"]) == ("Bearer v", "rerank-3-lite", 3)
    assert counted == [(usage.RERANK, "rerank-3-lite", 9)]


def test_it_is_on_for_pheasant_kb_once_there_is_a_key(monkeypatch: Any) -> None:
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    assert PheasantConfig().assistant.reranker.mode == "off"
    flagship = PheasantConfig.model_validate({"pheasant": {"name": "kb", "defaults": "flagship"}})
    assert flagship.assistant.reranker.mode == "auto"
    assert reranking.from_config(flagship) is None
    assert not [d for d in destinations.inventory(flagship) if d.capability == "reranking"]
    monkeypatch.setenv("VOYAGE_API_KEY", "v")
    found = reranking.from_config(flagship)
    assert found is not None
    assert found.model == "rerank-3-lite"
    listed = [d for d in destinations.inventory(flagship) if d.capability == "reranking"]
    assert [d.host for d in listed] == ["api.voyageai.com"]
    assert reranking.from_config(PheasantConfig()) is None
    assert reranking.from_config(SimpleNamespace()) is None


@pytest.mark.parametrize(
    "bad", [{"mode": "on"}, {"candidates": 1}, {"max_queries": 0}, {"timeout_seconds": 0}]
)
def test_bad_settings_are_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="assistant.reranker"):
        AssistantRerankerSettings(**bad)
