from __future__ import annotations

import json
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.persistence import workspace_scope  # noqa: E402
from pheasant.services import kb_scope, pack_scope, served  # noqa: E402
from tests.test_serving import ATLAS, Two, two  # noqa: E402,F401
from tests.test_workspace_tenants import HEADER, KB, _write, region  # noqa: E402,F401

PARTNER = {HEADER: "partner"}
SAID = "The quokka tariff is nine euros a day [1]."


def edit(two: Two, text: str) -> None:  # noqa: F811
    _write(two.root / "ws" / "atlas" / "handbook", {**ATLAS, "rates.md": text})
    with workspace_scope.pool():
        two.tools.engine.sync_source("atlas~handbook", "incremental")
    kb_scope.invalidate()


def quoted(two: Two) -> dict[str, Any]:  # noqa: F811
    asked = two.call(
        two.kim,
        "POST",
        "/assistant/chat",
        json={"question": "what is the quokka tariff"},
        headers=PARTNER,
    )
    found = next(c for c in asked["citations"] if c["title"] == "rates")
    assert found["origin"] == "served" and found["cite"]
    return {**found, "index": 1, "used": True}


def save(two: Two, status: int = 200, **body: Any) -> dict[str, Any]:  # noqa: F811
    citations = body.pop("citations", None) or [quoted(two)]
    body = {"kind": "report", "title": "Tariff", "markdown": SAID, "citations": citations, **body}
    return two.call(two.kim, "POST", "/artifacts", status, json=body, headers={HEADER: KB})


def look(two: Two, artifact: str, recheck: bool = True) -> dict[str, Any]:  # noqa: F811
    return two.call(
        two.kim,
        "GET",
        f"/artifacts/{artifact}",
        params={"recheck": recheck},
        headers={HEADER: KB},
    )


def page(two: Two, artifact: str) -> str:  # noqa: F811
    path = f"/artifacts/{artifact}/export"
    found = two.client.get(path, params={"format": "markdown"}, headers={**two.kim, HEADER: KB})
    assert found.status_code == 200, found.text
    return found.text


def test_a_saved_quote_keeps_its_words_and_says_when_they_were_read(two: Two) -> None:  # noqa: F811
    two.serve()
    saved = save(two)
    held = saved["payload"]["citations"][0]
    assert held["snapshot"].startswith("# Rates") or "nine euros" in held["snapshot"]
    assert held["knowledge_base"] == "partner" and held["read_at"]
    assert saved["validity"]["state"] == "confirmed"
    text = page(two, saved["id"])
    assert "still served this passage as quoted on" in text and "no longer provable" not in text


def test_a_statement_whose_source_changed_is_no_longer_provable(two: Two) -> None:  # noqa: F811
    two.serve()
    saved = save(two)
    edit(two, "# Rates\n\nThe quokka tariff is twelve euros a day.\n")
    before = look(two, saved["id"], recheck=False)
    assert before["validity"]["state"] == "confirmed"
    after = look(two, saved["id"])
    assert after["validity"]["state"] == "changed"
    assert after["validity"]["no_longer_provable"] == [1]
    held = after["payload"]["citations"][0]
    assert "nine euros" in held["snapshot"]
    assert held["validity"]["confirmed_at"] == saved["payload"]["citations"][0]["read_at"]
    text = page(two, saved["id"])
    assert "[1, no longer provable]" in text and "changed or removed this passage" in text
    listed = two.call(two.kim, "GET", "/artifacts", headers={HEADER: KB})["artifacts"]
    assert next(a for a in listed if a["id"] == saved["id"])["validity"]["state"] == "changed"
    edit(two, ATLAS["rates.md"])
    assert look(two, saved["id"])["validity"]["state"] == "confirmed"


def test_a_passage_that_only_moved_is_still_confirmed(two: Two) -> None:  # noqa: F811
    two.serve()
    citation = quoted(two)
    state = two.state
    ticket = state.rows("SELECT chunk_id FROM served_tickets WHERE ticket=?", (citation["cite"],))[
        0
    ]["chunk_id"]
    before, _, index = str(ticket).rpartition("=")
    with state.conn:
        state.conn.execute(
            "UPDATE served_tickets SET chunk_id=? WHERE ticket=?",
            (f"{before}={int(index) + 7:04d}", citation["cite"]),
        )
    assert save(two, citations=[citation])["validity"]["state"] == "confirmed"


def test_an_ended_grant_leaves_the_words_and_the_last_date(two: Two) -> None:  # noqa: F811
    grant = two.serve()
    saved = save(two)
    two.call(two.op, "DELETE", f"/knowledge-bases/atlas/grants/{grant}")
    with served._LOCK:
        served._FAILED.clear()
    after = look(two, saved["id"])
    held = after["payload"]["citations"][0]
    assert after["validity"]["state"] == "unavailable"
    assert "last confirmed on" in held["validity"]["note"] and "nine euros" in held["snapshot"]


def test_answers_without_passages_are_kept_as_read_once(two: Two) -> None:  # noqa: F811
    two.serve()
    citation = {k: v for k, v in quoted(two).items() if k != "cite"}
    saved = save(two, citations=[citation])
    assert saved["validity"]["state"] == "read_once"
    assert look(two, saved["id"])["validity"]["state"] == "read_once"


def test_a_conversation_and_a_draft_keep_served_quotes(two: Two) -> None:  # noqa: F811
    two.serve()
    citation = quoted(two)
    turn = {"question": "tariff?", "answer": {"answer": SAID, "citations": [citation]}}
    thread = save(two, kind="thread", markdown=None, turns=[turn])
    assert thread["validity"]["state"] == "confirmed"

    from pheasant.services import drafts
    from pheasant.services.draft_store import Caller

    context = two.tools.services
    with kb_scope.bound_owner(two.state, KB):
        made = drafts.create(
            context,
            drafts.NewDraft(
                request="the quokka tariff", text=SAID, citations=[citation], skip_questions=True
            ),
            Caller(principal="kim@contoso.com"),
        )
    held = [s for s in made["sources"] if s.get("origin") == "served"]
    assert held and "nine euros" in held[0]["text"]


def test_a_saved_quote_never_leaves_in_a_pack(two: Two) -> None:  # noqa: F811
    two.serve()
    saved = save(two)
    path = f"x/{saved['id']}.md"
    row = two.state.rows("SELECT payload_json FROM saved_artifacts WHERE id=?", (saved["id"],))[0]
    assert json.loads(row["payload_json"])["citations"][0]["origin"] == "served"

    class Rows:
        def rows(self, *_: Any) -> list[dict[str, Any]]:
            return [dict(row)]

    everything = type("Every", (), {"__contains__": lambda self, key: True})()
    assert pack_scope.sources_leave(Rows(), "artifacts", path, everything) is False


def test_a_question_to_a_served_knowledge_base_can_ask_to_be_kept(two: Two) -> None:  # noqa: F811
    two.serve()
    body = {"question": "quokka tariff", "save": True}
    refused = two.call(two.kim, "POST", "/assistant/chat", 422, json=body, headers=PARTNER)
    assert "default knowledge base" in refused["detail"]
    two.call(two.kim, "PUT", "/me/default-knowledge-base", json={"knowledge_base": KB})
    answered = two.call(two.kim, "POST", "/assistant/chat", json=body, headers=PARTNER)
    assert answered["citations"]


def test_the_agent_tool_checks_again_like_the_page(two: Two) -> None:  # noqa: F811
    two.serve()
    saved = save(two)
    edit(two, "# Rates\n\nThe quokka tariff is twelve euros a day.\n")
    from pheasant.services import artifacts

    with kb_scope.bound_owner(two.state, KB):
        kept = artifacts.get(two.tools.services, saved["id"])
    assert kept["validity"]["state"] == "confirmed"
    assert look(two, saved["id"])["validity"]["state"] == "changed"
