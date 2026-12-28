from __future__ import annotations

from typing import Any

import pytest

from pheasant.persistence import feedback_undo
from pheasant.services import unanswered
from pheasant.services.gaps import UnansweredMark, mark_unanswered
from tests.test_knowledge_gaps import _region

QUESTION = "how do I rotate the webhook signing secret"
URL = "https://beta.example.org/blog"


@pytest.fixture
def region(tmp_path) -> dict[str, Any]:
    return _region(tmp_path)


def _mark(client: Any, answer: str = "a1", question: str = QUESTION) -> dict[str, Any]:
    body = {"question": question, "reason": "no use"}
    reply = client.post(f"/interactions/{answer}/feedback", json=body)
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_a_mark_is_undone_at_once_and_from_the_log(region):
    client = region["client"]
    made = _mark(client)
    gap = made["gap"]["id"]
    assert [one["id"] for one in client.get("/gaps").json()["gaps"]] == [gap]

    undone = client.post("/feedback/undo", json={"interaction_id": "a1"}).json()
    assert (undone["undone"], undone["mark"]["id"]) == (1, made["feedback_id"])
    assert client.get("/gaps").json()["gaps"] == []
    told = client.get(f"/gaps/{gap}").json()
    assert "mark_undone" in {event["action"] for event in told["history"]}, told
    again = client.post("/feedback/undo", json={"feedback_id": made["feedback_id"]}).json()
    assert again["already_undone"]

    log = client.get("/feedback").json()["marks"]
    assert [(one["question"], bool(one["undone_at"])) for one in log] == [(QUESTION, True)]
    assert client.get("/feedback", params={"undone": False}).json()["marks"] == []
    _mark(client, "a2")
    assert [one["id"] for one in client.get("/gaps").json()["gaps"]] == [gap]


def test_a_gap_other_people_also_asked_stays_open(region):
    client = region["client"]
    _mark(client, "a1")
    _mark(client, "a2", "rotate webhook signing secret")
    client.post("/feedback/undo", json={"interaction_id": "a1"})
    [gap] = client.get("/gaps").json()["gaps"]
    assert gap["status"] == "open"


def test_an_unknown_mark_is_refused(region):
    reply = region["client"].post("/feedback/undo", json={"interaction_id": "nope"})
    assert (reply.status_code, reply.json()["code"]) == (404, "UNKNOWN_MARK")


def test_a_web_page_of_an_unanswered_question_is_not_synced_until_the_mark_is_undone(
    region,
):
    context, client = region["tools"].services, region["client"]
    kb_id = context.config.knowledge_base_id
    synced: list[str] = []

    class Port:
        local = False
        remove_documents = staticmethod(lambda name: {"queued_tasks": []})
        start_sync = staticmethod(lambda name: synced.append(name) or {"status": "queued"})

    object.__setattr__(context, "indexing", Port)
    from pheasant.services import web_research

    kept = web_research.keep_pages(context, [URL, "https://beta.example.org/used"])
    source = kept["source_name"]
    paths = {
        "https://beta.example.org/blog": "blog.html",
        "https://beta.example.org/used": "u.html",
    }
    assert set(kept["added"]) == set(paths)
    feedback_undo.brought(context.state, kb_id, source, paths, "a1", QUESTION, None)
    context.state.execute(
        "INSERT INTO document_uses(id,kb_id,source_id,relative_path,kind,cited,rank,run_id,"
        "surface,used_at) VALUES('u1',?,?,'u.html','answer',1,1,'other','ui','2026-01-01')",
        (kb_id, source),
    )
    made = mark_unanswered(context, UnansweredMark(question=QUESTION, interaction_id="a1"))
    assert made["web_pages"] == {
        "left_out": [URL],
        "still_used": ["https://beta.example.org/used"],
    }
    held = "SELECT relative_path FROM archived_documents"
    assert [row["relative_path"] for row in context.state.rows(held)] == [
        "beta.example.org/blog.txt"
    ]
    [mark] = client.get("/feedback").json()["marks"]
    assert mark["pages_left_out"] == [URL]

    synced.clear()
    done = unanswered.undo(context, answer_id="a1")
    assert done["pages_brought_back"] == [URL] and synced == [source]
    assert context.state.rows("SELECT 1 FROM archived_documents") == []
