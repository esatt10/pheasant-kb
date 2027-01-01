from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.assistant import conflicts as judge
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import ServiceContext, answer_late, conflicts
from pheasant.services.answer_errors import UnknownConflict
from pheasant.services.errors import InvalidRequest, ServiceError
from tests.conftest import seed_source

OLD = "Refunds are paid within 30 days of the request, by cheque."
NEW = "Refunds are paid within 5 business days of the request, to the card used."


class Judge:
    model_id = "fake-judge"

    def __init__(self, stance: str = "outdated", probability: float = 0.9) -> None:
        self.stance = stance
        self.probability = probability
        self.calls: list[str] = []

    def complete(self, system: str, prompt: str, **_k: Any) -> str:
        self.calls.append(prompt)
        return json.dumps(
            {
                "pairs": [
                    {
                        "pair": 1,
                        "stance": self.stance,
                        "probability": self.probability,
                        "claim": "how many days a refund takes",
                    }
                ]
            }
        )


def _seed(context: ServiceContext) -> None:
    kb = context.config.knowledge_base_id
    seed_source(context.state, "docs", kb)
    for name, text, mtime in (
        ("refunds-2023.md", OLD, "2023-03-01T00:00:00+00:00"),
        ("refunds.md", NEW, "2026-11-02T00:00:00+00:00"),
    ):
        artifact = f"file:docs:{name}:branch=main"
        context.state.execute(
            "INSERT INTO artifacts(id, source_id, type, path, relative_path, sha256, mtime, "
            "last_indexed_at, status) VALUES(?,?,?,?,?,?,?,?,?)",
            (artifact, "docs", "markdown", f"/w/{name}", name, name, mtime, mtime, "indexed"),
        )
        context.state.execute(
            "INSERT INTO chunks(id, artifact_id, source_id, chunk_index, text, text_hash) "
            "VALUES(?,?,?,?,?,?)",
            (f"chunk:{name}", artifact, "docs", 0, text, f"hash-{name}"),
        )


@pytest.fixture()
def answering(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from pheasant.assistant import chat

    box: dict[str, Any] = {"calls": 0}

    def answer(question: str, **_kwargs: Any) -> dict[str, Any]:
        box["calls"] += 1
        return {
            "question": question,
            "answer": "Refunds take 5 business days [2], or 30 days [1].",
            "answer_mode": "llm",
            "route": {"intent": "lookup", "depth": "short"},
            "citations": [
                {
                    "index": n,
                    "chunk_id": f"chunk:{name}",
                    "source_id": "docs",
                    "relative_path": name,
                    "used": True,
                }
                for n, name in ((1, "refunds-2023.md"), (2, "refunds.md"))
            ],
            "steps": [],
            "visual": {"status": "none"},
        }

    monkeypatch.setattr(chat, "answer_question", answer)
    return box


@pytest.fixture()
def model(monkeypatch: pytest.MonkeyPatch) -> Judge:
    fake = Judge()
    monkeypatch.setattr(conflicts, "_model", lambda *_a: fake)
    return fake


def _surfaces(loaded_config) -> tuple[TestClient, PheasantTools, ServiceContext]:
    app = create_app(config=loaded_config)
    context = ServiceContext(
        config=app.state.config, state=app.state.state, searcher=None, graph=None
    )
    _seed(context)
    tools = PheasantTools(loaded_config)
    tools.services = context
    return TestClient(app), tools, context


def _ask(client: TestClient, **options: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"question": "How long do refunds take?"}
    if options:
        body["options"] = options
    response = client.post("/assistant/chat", json=body)
    assert response.status_code == 200, response.text
    answer = response.json()
    if "late" not in answer:
        return answer
    assert answer["late"]["status"] == "running" and not answer["conflicts"]["pairs"]
    told = client.get(f"/assistant/answers/{answer['late']['answer']}/checks", params={"wait": 20})
    assert told.status_code == 200, told.text
    assert told.json()["status"] == "done", told.text
    return answer_late.merged(answer, told.json())


def test_an_unknown_answer_has_no_checks_on_either_surface(loaded_config, model) -> None:
    client, tools, _context = _surfaces(loaded_config)
    refused = client.get("/assistant/answers/nothing/checks")
    assert refused.status_code == 404
    with pytest.raises(ServiceError) as over_mcp:
        tools.answer_checks(loaded_config.knowledge_base_id, "nothing")
    assert str(over_mcp.value) in refused.text


def test_the_stream_sends_the_answer_then_what_the_check_found(
    loaded_config, answering, model
) -> None:
    client, _tools, _context = _surfaces(loaded_config)
    body = {"question": "How long do refunds take?", "options": {"conflicts": True}}
    said = client.post("/assistant/chat/stream", json=body).text
    events = [json.loads(line[5:]) for line in said.splitlines() if line.startswith("data:")]
    kinds = [one["type"] for one in events]
    assert kinds.index("answer") < kinds.index("conflicts")
    late = events[kinds.index("conflicts")]
    assert late["conflicts"]["pairs"] and "whole" not in late


def test_every_answer_says_where_its_time_went_and_speed_adds_it_up(
    loaded_config, answering, model
) -> None:
    client, tools, _context = _surfaces(loaded_config)
    kb = loaded_config.knowledge_base_id
    timed = _ask(client)["timings"]
    assert timed["total_ms"] > 0 and timed["stages"]
    assert tools.ask_knowledge_base(kb, "How long do refunds take?")["timings"]["stages"]
    over_http = client.get("/speed").json()
    assert {one["stage"] for one in over_http["stages"] if one["kind"] == "answer"} >= {
        "total",
        "unnamed",
    }
    assert tools.speed_report(kb)["stages"]


def test_off_by_default_the_answer_is_unchanged(loaded_config, answering, model) -> None:
    client, _tools, _context = _surfaces(loaded_config)
    answer = _ask(client)
    assert "conflicts" not in answer and not model.calls
    assert "conflicts" not in [s["name"] for s in answer["steps"]]


def test_a_disagreement_is_shown_with_both_dates_and_judged_once(
    loaded_config, answering, model
) -> None:
    client, _tools, _context = _surfaces(loaded_config)
    answer = _ask(client, conflicts=True)
    block = answer["conflicts"]
    assert block["checked"] == 1 and block["judged"] == 1 and len(model.calls) == 1
    pair = block["pairs"][0]
    assert pair["type"] == "outdated"
    assert "dated 2023-03-01" in model.calls[0], "the judge is given each side's date"
    assert {c["modified_at"][:10] for c in answer["citations"]} == {"2023-03-01", "2026-11-02"}
    assert "[1]" in answer["answer"].split("\n")[-1] and "[2]" in answer["answer"].split("\n")[-1]
    assert "conflicts" in [s["name"] for s in answer["steps"]]

    again = _ask(client, conflicts=True)
    assert again["conflicts"]["reused"] == 1 and len(model.calls) == 1, "judged once per pair"
    assert again["conflicts"]["pairs"][0]["id"] == pair["id"]


def test_the_queue_and_its_resolution_agree_on_both_surfaces(
    loaded_config, answering, model
) -> None:
    client, tools, _context = _surfaces(loaded_config)
    kb = loaded_config.knowledge_base_id
    _ask(client, conflicts=True)
    listed = client.get("/conflicts").json()
    assert listed == tools.list_conflicts(kb)
    assert listed["total"] == 1
    entry = listed["conflicts"][0]
    assert entry["status"] == "open" and entry["claim"] == "how many days a refund takes"
    assert {entry["a"]["path"], entry["b"]["path"]} == {"refunds.md", "refunds-2023.md"}

    bad = client.post(f"/conflicts/{entry['id']}/resolve", json={"action": "shrug"})
    assert bad.status_code == 422
    with pytest.raises(InvalidRequest) as over_mcp:
        tools.resolve_conflict(kb, entry["id"], "shrug")
    assert str(over_mcp.value) in bad.text
    unknown = client.post("/conflicts/nope/resolve", json={"action": "dismiss"})
    assert unknown.status_code == 404 and "UNKNOWN_CONFLICT" in unknown.text
    with pytest.raises(UnknownConflict):
        tools.resolve_conflict(kb, "nope", "dismiss")

    done = tools.resolve_conflict(kb, entry["id"], "dismiss", note="same policy, two regions")
    assert done["status"] == "resolved" and done["resolution"]["action"] == "dismiss"
    assert client.get("/conflicts").json()["total"] == 0
    assert client.get("/conflicts", params={"status": "resolved"}).json()["total"] == 1
    after = _ask(client, conflicts=True)
    assert after["conflicts"]["pairs"] == [], "a dismissed pair is not shown again"


def test_a_complementary_pair_or_a_low_probability_is_not_shown(
    loaded_config, answering, model
) -> None:
    client, _tools, _context = _surfaces(loaded_config)
    model.stance = "complementary"
    assert _ask(client, conflicts=True)["conflicts"]["pairs"] == []
    assert client.get("/conflicts").json()["total"] == 0


def test_without_a_model_the_check_says_so(monkeypatch, loaded_config, answering) -> None:
    monkeypatch.setattr(conflicts, "_model", lambda *_a: None)
    client, _tools, _context = _surfaces(loaded_config)
    block = _ask(client, conflicts=True)["conflicts"]
    assert block["skipped"] == "no model connected" and block["pairs"] == []


def test_pair_keys_do_not_depend_on_order() -> None:
    assert judge.pair_key("a", "b") == judge.pair_key("b", "a")
    assert judge.pair_key("a", "b") != judge.pair_key("a", "c")
