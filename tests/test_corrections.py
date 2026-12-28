from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from pheasant.assistant import corrected
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import corrections as store
from pheasant.persistence import time_travel
from pheasant.services import ServiceContext, answer_reuse, corrections
from pheasant.services.errors import ServiceError
from tests.test_knowledge_gaps import _region

QUESTION = "Which port does the web interface use?"
RIGHT = "The web interface uses port 9443 since the June release"
PAGE = {"source": "docs", "path": "guide/deploy.md"}


@pytest.fixture
def region(tmp_path) -> dict[str, Any]:
    return _region(tmp_path)


def _add(region: dict[str, Any], **body: Any) -> dict[str, Any]:
    sent = {"correct": RIGHT, "question": QUESTION, "documents": [PAGE], **body}
    reply = region["client"].post("/corrections", json=sent)
    assert reply.status_code == 200, reply.text
    return reply.json()["correction"]


def _search(region: dict[str, Any], query: str = QUESTION) -> dict[str, Any]:
    return region["client"].post("/search", json={"query": query, "max_results": 5}).json()


def _ask(region: dict[str, Any], question: str = QUESTION) -> dict[str, Any]:
    body = {"question": question, "options": {"decisions": "off"}}
    return region["client"].post("/assistant/chat", json=body).json()


def _origins(answer: dict[str, Any]) -> list[str | None]:
    return [citation.get("origin") for citation in answer["citations"]]


def test_a_correction_reaches_search_answers_and_the_page_until_it_is_undone(region):
    client = region["client"]
    assert "corrections" not in _search(region)
    assert "correction" not in _origins(_ask(region))

    made = _add(region, wrong="The web interface is on port 8765")
    assert (made["state"], made["documents"]) == ("active", [PAGE])
    found = _search(region)
    assert [one["correct"] for one in found["corrections"]] == [RIGHT]
    assert any(made["id"] in hit.get("corrected_by", []) for hit in found["results"])
    answer = _ask(region)
    assert "correction" in _origins(answer) and "9443" in str(answer)
    opened = client.get(
        "/documents/content", params={"path": PAGE["path"], "source_name": "docs"}
    ).json()
    assert [one["id"] for one in opened["corrections"]] == [made["id"]]
    assert "corrections" not in _search(region, "reciprocal rank fusion arms")

    undone = client.post(f"/corrections/{made['id']}/undo", json={"note": "I was wrong"})
    assert undone.json()["correction"]["state"] == "undone"
    assert "corrections" not in _search(region)
    assert "correction" not in _origins(_ask(region))
    again = client.post(f"/corrections/{made['id']}/undo", json={})
    assert (again.status_code, again.json()["code"]) == (409, "CORRECTION_SETTLED")


def _move(state: Any, entry_id: str, days: int) -> str:
    then = datetime.now(UTC) - timedelta(days=days)
    at = then.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    state.execute("ALTER TABLE corrections DISABLE TRIGGER USER")
    state.execute("UPDATE corrections SET created_at=? WHERE id=?", (at, entry_id))
    state.execute("ALTER TABLE corrections ENABLE TRIGGER USER")
    return at


def test_the_ledger_reads_as_it_was_at_any_moment(region):
    client, state = region["client"], region["tools"].state
    first = _add(region, correct="Port 9000")
    _move(state, first["id"], 20)
    second = _add(region, correct="Port 9443")
    _move(state, second["id"], 10)

    def on(days: int) -> dict[str, str]:
        instant = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        listed = client.get("/corrections", params={"as_of": instant}).json()["corrections"]
        entries = store.entries(state, listed and region["tools"].config.knowledge_base_id, instant)
        assert len(entries) == len(listed)
        return {one["correct"]: one["state"] for one in listed}

    assert on(25) == {}
    assert on(15) == {"Port 9000": "active"}
    assert on(5) == {"Port 9000": "replaced", "Port 9443": "active"}

    client.post(f"/corrections/{second['id']}/undo", json={})
    now = client.get("/corrections").json()
    assert {one["correct"]: one["state"] for one in now["corrections"]} == {
        "Port 9000": "active",
        "Port 9443": "undone",
    }
    assert on(5) == {"Port 9000": "replaced", "Port 9443": "active"}


def test_an_as_of_search_uses_the_corrections_of_that_day(region, monkeypatch):
    state = region["tools"].state
    kb_id = region["tools"].config.knowledge_base_id
    made = _add(region)
    _move(state, made["id"], 10)
    context: ServiceContext = region["tools"].services

    def seen(days: int) -> list[str]:
        instant = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        monkeypatch.setattr(time_travel, "bound", lambda: instant)
        payload = {"results": [{"source_id": "docs", "relative_path": PAGE["path"]}]}
        corrections.attach(context, kb_id, QUESTION, payload)
        held = corrected.Corrected(state, kb_id, context.config.security, set)
        hits = held.hits(QUESTION, payload["results"], False)
        assert len(hits) == len(payload.get("corrections", []))
        return [one["correct"] for one in payload.get("corrections", [])]

    assert seen(15) == []
    assert seen(5) == [RIGHT]


def test_the_ledger_cannot_be_rewritten_or_deleted(region):
    state = region["tools"].state
    made = _add(region)
    for statement in (
        "UPDATE corrections SET correct='x' WHERE id=?",
        "DELETE FROM corrections WHERE id=?",
    ):
        with pytest.raises(Exception, match="append-only"):
            state.execute(statement, (made["id"],))
    assert store.entries(state, region["tools"].config.knowledge_base_id)[0]["correct"] == RIGHT


def test_an_agent_only_proposes_and_a_person_decides(region):
    client, tools = region["client"], region["tools"]
    request = corrections.CorrectionRequest(
        RIGHT, QUESTION, documents=(PAGE,), channel="mcp", by_agent=True
    )
    made = corrections.add(tools.services, request)["correction"]
    assert made["state"] == "proposed"
    assert "corrections" not in _search(region)
    accepted = client.post(f"/corrections/{made['id']}/decision", json={"action": "accept"})
    assert accepted.json()["correction"]["state"] == "active"
    assert "corrections" in _search(region)
    with pytest.raises(ServiceError, match="A person undoes"):
        corrections.undo(tools.services, made["id"], by_agent=True)
    second = corrections.add(tools.services, request)["correction"]
    refused = client.post(f"/corrections/{second['id']}/decision", json={"action": "reject"})
    assert refused.json()["correction"]["state"] == "undone"
    assert "corrections" in _search(region)


def test_a_correction_ends_the_reuse_of_an_earlier_answer(region):
    context: ServiceContext = region["tools"].services
    kb_id = context.config.knowledge_base_id
    assert store.generation(context.state, kb_id) is None
    _add(region)
    first = store.generation(context.state, kb_id)
    _add(region, correct="Port 1")
    assert first and store.generation(context.state, kb_id) != first
    assert "corrections.generation" in open(answer_reuse.__file__, encoding="utf-8").read()


def test_a_correction_that_cannot_be_made_leaves_nothing(region):
    target = {"extension": "nope", "source": "x", "id": "y", "field": "z"}
    for body in ({"correct": "  "}, {"target": target}):
        sent = {"correct": RIGHT, "question": QUESTION, **body}
        assert region["client"].post("/corrections", json=sent).status_code == 422
    assert region["client"].get("/corrections").json()["total"] == 0


def test_both_surfaces_list_the_same_ledger(region):
    _add(region)
    tools: PheasantTools = region["tools"]
    listed = corrections.listing(tools.services, corrections.CorrectionQuery())
    assert region["client"].get("/corrections").json()["corrections"] == listed["corrections"]


def test_saying_it_is_wrong_in_chat_drafts_the_correction(region):
    client = region["client"]
    previous = {
        "question": QUESTION,
        "answer": "Open it on port 8765 [1]. It starts with docker compose.",
        "answer_id": "a1",
        "documents": [PAGE],
    }

    def say(text: str, **more: Any) -> dict[str, Any]:
        return client.post("/agent/talk", json={"text": text, "answer": False, **more}).json()

    reply = say("That's wrong, it should be port 9443", previous=previous)
    [card] = reply["parts"]
    assert (reply["intent"], card["type"]) == ("correction", "correction")
    assert card["correct"] == "it should be port 9443"
    assert card["wrong"] == "Open it on port 8765."
    assert (card["question"], card["documents"]) == (QUESTION, [PAGE])
    assert client.get("/corrections").json()["total"] == 0

    for text in ("That's wrong, it should be port 9443", "no, use the other port"):
        assert say(text)["intent"] == "question"
    for text in ("Is that wrong?", "no problem", "What is the correct answer for billing?"):
        assert say(text, previous=previous)["intent"] == "question"
    assert say("@correct the port is 9443")["parts"][0]["correct"] == "the port is 9443"
