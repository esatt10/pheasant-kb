from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import (
    ServiceContext,
    answer_extras,
    answer_late,
    answer_reuse,
    evidence_state,
    watch_recheck,
)
from pheasant.services.errors import InvalidRequest

QUESTION = "How long do refunds take?"


@pytest.fixture()
def answering(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from pheasant.assistant import chat

    box: dict[str, Any] = {"calls": 0, "questions": []}

    def answer(question: str, **_kwargs: Any) -> dict[str, Any]:
        box["calls"] += 1
        box["questions"].append(question)
        return {
            "question": question,
            "answer": f"Refunds take 5 days [1]. (answer {box['calls']})",
            "answer_mode": "llm",
            "route": {"intent": "lookup", "depth": "short"},
            "citations": [{"index": 1, "source_id": "docs", "relative_path": "refunds.md"}],
            "steps": [
                {
                    "name": "answer",
                    "duration_seconds": 0.4,
                    "provider_calls": 1,
                    "input_tokens": 900,
                    "cached_input_tokens": 600,
                    "output_tokens": 80,
                    "model": "fake-writer",
                }
            ],
            "visual": {"status": "none"},
        }

    monkeypatch.setattr(chat, "answer_question", answer)
    return box


@pytest.fixture()
def evidence(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    box: dict[str, Any] = {
        "entries": [
            {
                "document": "file:docs:refunds.md:branch=main",
                "source": "docs",
                "path": "refunds.md",
                "sha256": "a",
                "chunks": ["c1"],
            }
        ],
        "calls": 0,
        "scopes": [],
        "state": "s1",
    }

    def found(context, question, principal, sources, scope=None):
        box["calls"] += 1
        box["scopes"].append(scope)
        return [dict(e) for e in box["entries"]]

    monkeypatch.setattr(watch_recheck, "evidence", found)
    monkeypatch.setattr(evidence_state, "token", lambda *_a: box["state"])
    return box


def _surfaces(loaded_config) -> tuple[TestClient, PheasantTools, ServiceContext]:
    app = create_app(config=loaded_config)
    context = ServiceContext(
        config=app.state.config, state=app.state.state, searcher=None, graph=None
    )
    tools = PheasantTools(loaded_config)
    tools.services = context
    return TestClient(app), tools, context


def _ask(client: TestClient, question: str = QUESTION, **extra: Any) -> dict[str, Any]:
    response = client.post("/assistant/chat", json={"question": question, **extra})
    assert response.status_code == 200, response.text
    assert answer_late.settle()
    return response.json()


def test_reuse_is_off_by_default_and_every_answer_carries_a_receipt(
    loaded_config, answering, evidence
) -> None:
    client, _tools, _context = _surfaces(loaded_config)
    first = _ask(client)
    second = _ask(client)
    assert answering["calls"] == 2, "off by default: every repeat is answered anew"
    assert evidence["calls"] == 0, "no fingerprint search while reuse is off"
    assert "reuse" not in first and "reuse" not in second
    receipt = first["receipt"]
    assert receipt["model_calls"] == 1 and receipt["reused"] is False
    assert receipt["input_tokens"] == 900 and receipt["output_tokens"] == 80
    assert receipt["cached_input_tokens"] == 600 and receipt["cached_share"] == 0.667
    assert receipt["steps"][0]["name"] == "answer"
    assert "cost" in receipt, "an unauthenticated region is its operator's"


def test_a_repeat_with_unchanged_evidence_is_served_without_a_model_call(
    loaded_config, answering, evidence
) -> None:
    client, tools, _context = _surfaces(loaded_config)
    on = client.put("/assistant/reuse/settings", json={"mode": "auto"}).json()
    assert on["mode"] == "auto" and on["changed"] == ["mode"]

    first = _ask(client)
    assert first["reuse"]["hit"] is False and first["reuse"]["kept_as"].startswith("ans_")
    repeat = _ask(client, "  how long do REFUNDS take? ")
    assert answering["calls"] == 1, "the repeat made no model call"
    assert repeat["answer"] == first["answer"]
    assert repeat["reuse"]["hit"] is True and repeat["reuse"]["checked"] == "state"
    assert repeat["reuse"]["reused_answer_id"] == first["reuse"]["kept_as"]
    assert repeat["reuse"]["sources"] == 1
    assert [s["name"] for s in repeat["steps"]] == ["reuse"]
    assert repeat["receipt"]["reused"] is True and repeat["receipt"]["model_calls"] == 0
    assert evidence["scopes"][-1]["live"] == "exclude", "the check is the region's own search"

    stored = client.get("/assistant/reuse/settings").json()["stored"]
    assert stored == {"answers": 1, "hits": 1}
    assert tools.configure_answer_reuse(loaded_config.knowledge_base_id)["stored"] == stored

    evidence["state"] = "s2"
    searches = evidence["calls"]
    moved = _ask(client)
    assert answering["calls"] == 1, "something else changed; this question's evidence did not"
    assert moved["reuse"]["checked"] == "evidence" and evidence["calls"] > searches

    assert not [key for key in moved if key.startswith("_")]
    searches = evidence["calls"]
    again = _ask(client)
    assert again["reuse"]["checked"] == "state" and evidence["calls"] == searches
    assert again["answer"] == first["answer"] and again["entities"] == moved["entities"]
    assert again["reuse"]["reused_answer_id"] == first["reuse"]["kept_as"]

    evidence["state"] = None
    unreadable = _ask(client)
    assert unreadable["reuse"]["checked"] == "evidence"
    assert not [key for key in unreadable if key.startswith("_")]

    evidence["state"] = "s3"
    evidence["entries"][0]["sha256"] = "b"
    changed = _ask(client)
    assert answering["calls"] == 2, "changed evidence is answered anew"
    assert changed["reuse"]["hit"] is False


@pytest.mark.parametrize(
    "extra",
    [
        {"reuse": "off"},
        {"history": [{"question": "Refunds?", "answer": "Five days."}]},
        {"options": {"explain": True}},
    ],
)
def test_what_is_always_answered_fresh(loaded_config, answering, evidence, extra) -> None:
    client, _tools, _context = _surfaces(loaded_config)
    client.put("/assistant/reuse/settings", json={"mode": "auto"})
    _ask(client)
    again = _ask(client, **extra)
    assert answering["calls"] == 2
    assert not (again.get("reuse") or {}).get("hit")


def test_at_fresh_asks_anew_and_is_not_part_of_the_question(
    loaded_config, answering, evidence
) -> None:
    client, _tools, _context = _surfaces(loaded_config)
    client.put("/assistant/reuse/settings", json={"mode": "auto"})
    _ask(client)
    fresh = _ask(client, "@fresh " + QUESTION)
    assert answering["calls"] == 2
    assert answering["questions"][-1] == QUESTION, "the keyword is removed before answering"
    assert not (fresh.get("reuse") or {}).get("hit")


def test_mcp_asks_with_reuse_and_reads_the_same_kept_answer(
    loaded_config, answering, evidence
) -> None:
    client, tools, _context = _surfaces(loaded_config)
    kb = loaded_config.knowledge_base_id
    tools.configure_answer_reuse(kb, mode="auto")
    first = tools.ask_knowledge_base(kb, QUESTION)
    assert answer_late.settle()
    assert first["reuse"]["hit"] is False and "receipt" in first
    hit = tools.ask_knowledge_base(kb, QUESTION)
    assert hit["reuse"]["hit"] is True and answering["calls"] == 1
    fresh = tools.ask_knowledge_base(kb, QUESTION, reuse="off")
    assert not (fresh.get("reuse") or {}).get("hit") and answering["calls"] == 2


def test_evidence_that_moves_while_the_answer_is_written_keeps_nothing(
    loaded_config, answering, evidence, monkeypatch
) -> None:
    client, _tools, _context = _surfaces(loaded_config)
    client.put("/assistant/reuse/settings", json={"mode": "auto"})
    states = iter(f"s{n}" for n in range(100))
    monkeypatch.setattr(evidence_state, "token", lambda *_a: next(states))
    _ask(client)
    assert client.get("/assistant/reuse/settings").json()["stored"]["answers"] == 0


def test_a_repeat_is_not_renewed_when_something_changed_during_the_check(
    loaded_config, answering, evidence, monkeypatch
) -> None:
    client, _tools, _context = _surfaces(loaded_config)
    client.put("/assistant/reuse/settings", json={"mode": "auto"})
    _ask(client)
    states = iter(["s2", "s3", "s2", "s2"])
    monkeypatch.setattr(evidence_state, "token", lambda *_a: next(states))
    assert _ask(client)["reuse"]["checked"] == "evidence"
    searches = evidence["calls"]
    assert _ask(client)["reuse"]["checked"] == "evidence" and evidence["calls"] > searches


def test_the_real_state_token_moves_with_what_an_answer_may_read(loaded_config) -> None:
    _client, _tools, context = _surfaces(loaded_config)
    before = evidence_state.token(context, "dana")
    assert before is not None and before == evidence_state.token(context, "dana")
    context.state.execute(
        "INSERT INTO region_settings(kb_id, section, data_json, updated_at) VALUES(?,?,?,?)",
        (loaded_config.knowledge_base_id, "speed_test", "{}", "2026-12-31T00:00:00+00:00"),
    )
    assert evidence_state.token(context, "dana") != before


def test_a_receipt_reads_back_as_it_was_written_in_a_few_statements(loaded_config) -> None:
    from pheasant.services import evidence_index

    _client, _tools, context = _surfaces(loaded_config)
    cites = [
        {
            "origin": "kb",
            "document_id": f"file:docs:{n}.md",
            "chunk_id": f"c{n}",
            "source": "docs",
            "path": f"{n}.md",
            "stages": ["returned", "cited"],
        }
        for n in range(10)
    ]
    for run in ("one", "two"):
        told = evidence_index.record_compact(
            context.state, "dana", run, kind="ask", query="q", occurrences=cites, strict=True
        )
        assert told["postings"] == 10
        held = evidence_index.decode_receipt(context.state, "dana", run)
        kept = [
            {key: one[key] for key in ("document_id", "chunk_id", "source", "path", "stages")}
            for one in held["occurrences"]
        ]
        assert kept == [{key: one[key] for key in kept[0]} for one in cites]
    rows = evidence_index.reverse_by_document(context.state, "dana", "kb", "file:docs:3.md")
    assert {(one["run_id"], one["stage"]) for one in rows} == {
        (run, stage) for run in ("one", "two") for stage in ("returned", "cited")
    }
    empty = evidence_index.record_compact(
        context.state, "dana", "none", kind="ask", query="q", occurrences=[], strict=True
    )
    assert empty["postings"] == 0


def test_a_sync_that_changes_a_source_forgets_what_read_it(
    loaded_config, answering, evidence
) -> None:
    client, _tools, context = _surfaces(loaded_config)
    client.put("/assistant/reuse/settings", json={"mode": "auto"})
    _ask(client)
    other = SimpleNamespace(source_id="elsewhere", changed_content=True)
    answer_reuse.consume(context, [other])
    assert client.get("/assistant/reuse/settings").json()["stored"]["answers"] == 1
    touched = SimpleNamespace(source_id="docs", changed_content=True)
    answer_reuse.consume(context, [touched])
    assert client.get("/assistant/reuse/settings").json()["stored"]["answers"] == 0
    _ask(client)
    assert answering["calls"] == 2


def test_clearing_and_settings_refusals_are_the_same_on_both_surfaces(
    loaded_config, answering, evidence
) -> None:
    client, tools, _context = _surfaces(loaded_config)
    kb = loaded_config.knowledge_base_id
    bad = client.put("/assistant/reuse/settings", json={"mode": "sometimes"})
    assert bad.status_code == 422
    with pytest.raises(InvalidRequest) as over_mcp:
        tools.configure_answer_reuse(kb, mode="sometimes")
    assert str(over_mcp.value) in bad.text
    unknown = client.put("/assistant/reuse/settings", json={"provider": "x"})
    assert unknown.status_code == 422 and "unknown answer reuse setting" in unknown.text

    client.put("/assistant/reuse/settings", json={"mode": "auto", "ttl_seconds": 120})
    _ask(client)
    cleared = client.delete("/assistant/reuse").json()
    assert cleared == {"knowledge_base": kb, "cleared": 1}
    _ask(client)
    assert answering["calls"] == 2


def test_cost_is_shown_to_an_operator_only(monkeypatch: pytest.MonkeyPatch, loaded_config) -> None:
    from pheasant.services import usage

    cost = SimpleNamespace(micros=12_500, priced_calls=2, unpriced={"x-model"})
    payload = {"steps": [], "server_processing_ms": 1500.0}
    shown = answer_extras.receipt(loaded_config, payload, cost)
    assert shown["seconds"] == 1.5
    assert shown["cost"] == {"usd": 0.0125, "priced_calls": 2, "unpriced_models": ["x-model"]}
    monkeypatch.setattr(usage, "is_operator", lambda _config: False)
    assert "cost" not in answer_extras.receipt(loaded_config, payload, cost)
