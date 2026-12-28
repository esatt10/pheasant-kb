from __future__ import annotations

from typing import Any

import pytest

from pheasant.persistence import document_uses as store
from pheasant.services import document_uses
from pheasant.services.errors import ServiceError
from tests.test_knowledge_gaps import _region


@pytest.fixture
def region(tmp_path) -> dict[str, Any]:
    return _region(tmp_path)


def _usage(region: dict[str, Any], **params: Any) -> dict[str, Any]:
    reply = region["client"].get("/usage/sources", params=params)
    assert reply.status_code == 200, reply.text
    return reply.json()


def _ask(region: dict[str, Any], question: str) -> dict[str, Any]:
    return region["client"].post("/assistant/chat", json={"question": question}).json()


def test_a_search_an_answer_and_an_opening_are_each_counted_once_per_document(region):
    client = region["client"]
    [row] = _usage(region)["sources"]
    assert (row["name"], row["documents"], row["found"], row["cited"]) == ("docs", 2, 0, 0)

    client.post("/search", json={"query": "hybrid retrieval arms", "max_results": 5})
    after_search = _usage(region, source_name="docs")
    named = {one["name"]: one for one in after_search["documents"]}
    assert (named["guide/search.md"]["found"], named["guide/search.md"]["cited"]) == (1, 0)

    answer = _ask(region, "What does hybrid retrieval fuse?")
    used = {c["relative_path"] for c in answer["citations"] if c.get("used")}
    assert used
    client.get("/documents/content", params={"path": "guide/search.md", "source_name": "docs"})
    found = _usage(region, source_name="docs", path="guide/search.md")
    assert (found["total"]["cited"], found["total"]["opened"]) == (1, 1)
    assert {entry["kind"] for entry in found["log"]} == {"search", "answer", "opened"}
    assert found["ever"]["first_used_on"] == found["trend"][0]["day"]
    whole = _usage(region)
    assert whole["total"]["cited"] == len(used)
    assert whole["sources"][0]["last_used_at"]


def test_never_used_documents_come_first_when_asked_for(region):
    for _ in range(2):
        region["client"].post("/search", json={"query": "reciprocal rank fusion", "max_results": 1})
    listed = _usage(region, source_name="docs", sort="unused")["documents"]
    assert listed[0]["found"] <= listed[-1]["found"] and listed[-1]["found"] >= 2


def test_the_totals_outlive_the_log(region):
    state = region["tools"].state
    region["client"].post("/search", json={"query": "hybrid retrieval", "max_results": 5})
    store.WRITER.flush()
    state.execute("UPDATE document_uses SET used_at='2020-01-01T00:00:00.000000Z'")
    store.prune(state)
    found = _usage(region, source_name="docs", path="guide/search.md")
    assert found["log"] == [] and found["ever"]["found"] == 1


def test_a_failure_to_count_never_fails_the_search(region, monkeypatch):
    def broken(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("no")

    monkeypatch.setattr(store.WRITER, "add", broken)
    reply = region["client"].post("/search", json={"query": "hybrid retrieval"})
    assert reply.status_code == 200 and reply.json()["results"]


def test_both_surfaces_refuse_the_same_way(region):
    context = region["tools"].services
    for query in ({"sort": "x"}, {"days": 0}, {"path": "a.md"}):
        reply = region["client"].get("/usage/sources", params=query)
        with pytest.raises(ServiceError) as refused:
            document_uses.usage(context, document_uses.UseQuery(**query))
        assert reply.json()["detail"] == str(refused.value)


def test_uses_still_waiting_are_written_when_the_database_closes(region, monkeypatch):
    state = region["tools"].state
    written: list[int] = []
    store.WRITER.flush()
    monkeypatch.setattr(store, "write", lambda _state, uses: written.append(len(uses)))
    closed: list[list[int]] = []
    monkeypatch.setattr(state.backend, "close", lambda: closed.append(list(written)))
    region["client"].post("/search", json={"query": "hybrid retrieval", "max_results": 5})
    state.close()
    assert closed and sum(closed[0]) >= 1
