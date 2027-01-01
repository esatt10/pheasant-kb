from __future__ import annotations

import copy
import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.evaluation.contracts import EvaluatedQuery, Variant
from pheasant.evaluation.replay import ReplayEngine
from pheasant.graph.query_service import GraphQueryClient, RemoteGraph
from pheasant.graph.sql import SqlGraph
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import pg_driver
from pheasant.search import hybrid
from pheasant.services import answer_late, attachments, retrieval, watch_recheck, watches
from pheasant.services.assistant import AnswerRequest

QUESTION = "When do deploys freeze?"
LIMIT = 0.4


class GraphArm:
    def __init__(self, real: Any) -> None:
        self.real = real
        self.state: Any = None
        self.extra: list[dict[str, Any]] = []
        self.slow = False

    def __call__(self, graph: Any, query: str, **kwargs: Any) -> list[dict[str, Any]]:
        if self.slow:
            self.state.rows("SELECT pg_sleep(?)", (LIMIT * 4,))
        return [dict(hit) for hit in self.extra]


@pytest.fixture()
def region(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    for name, text in {
        "deploys.md": "# Deploys\n\n## Freeze windows\n\nDeploys freeze on Fridays.\n",
        "workers.md": "# Workers\n\nReplicas follow the queue.\n",
    }.items():
        (workspace / name).write_text(text, encoding="utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "defaults": "standalone",
                "name": "skips",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "server": {"host": "127.0.0.1"},
            "storage": {"graph_snapshots": False},
            "assistant": {"reuse": {"mode": "auto"}},
            "sources": [
                {
                    "name": "docs",
                    "type": "markdown_folder",
                    "path": str(workspace),
                    "include": ["**/*.md"],
                }
            ],
        }
    )
    config.artifacts.index_on_save = False
    monkeypatch.setattr(hybrid, "GRAPH_ARM_SECONDS", LIMIT)
    arm = GraphArm(hybrid.search_graph)
    monkeypatch.setattr(hybrid, "search_graph", arm)
    tools = PheasantTools(config)
    tools.engine.sync_source("docs", "full")
    arm.state = tools.engine.state
    found = arm.state.rows("SELECT id FROM artifacts WHERE relative_path = 'workers.md'")
    arm.extra = [
        {
            "kind": "node",
            "node_id": str(found[0]["id"]),
            "artifact_id": str(found[0]["id"]),
            "source_id": "docs",
            "relative_path": "workers.md",
            "title": "workers.md",
            "type": "file",
            "score": 1.0,
        }
    ]
    client = TestClient(create_app(config, config_path=str(tmp_path / "pheasant.yaml")))
    return {"tools": tools, "client": client, "arm": arm, "context": tools.services}


def _changes(region: dict[str, Any]) -> int:
    return int(region["arm"].state.rows("SELECT COUNT(*) AS n FROM watch_changes")[0]["n"])


def _watched(region: dict[str, Any]) -> dict[str, Any]:
    row = region["arm"].state.rows(
        "SELECT payload_json FROM saved_artifacts WHERE kind = 'question'"
    )[0]
    return json.loads(row["payload_json"])


def _count_answers(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []
    real = watch_recheck._answer

    def answer(context: Any, question: str, *args: Any) -> dict[str, Any]:
        asked.append(question)
        return real(context, question, *args)

    monkeypatch.setattr(watch_recheck, "_answer", answer)
    return asked


def test_a_slow_graph_arm_is_not_a_change_to_a_watched_question(region, monkeypatch) -> None:
    context = region["context"]
    watches.watch(context, watches.WatchRequest(question=QUESTION, principal="dana"))
    before = _watched(region)
    assert "workers.md" in {entry["path"] for entry in before["watch"]["evidence"]}
    asked = _count_answers(monkeypatch)

    region["arm"].slow = True
    tally = watch_recheck.recheck(context)

    assert tally["unchanged"] == 1 and tally["checked"] == 1
    assert asked == [] and _changes(region) == 0
    assert _watched(region) == before


def test_evidence_that_is_still_unknown_keeps_the_fingerprint_and_is_read_again(
    region, monkeypatch
) -> None:
    context = region["context"]
    watches.watch(context, watches.WatchRequest(question=QUESTION, principal="dana"))
    before = _watched(region)
    asked = _count_answers(monkeypatch)
    real = retrieval.search
    monkeypatch.setattr(
        retrieval, "search", lambda *_a, **_k: {"results": [], "arms_skipped": ["graph"]}
    )

    assert watch_recheck.recheck(context)["unknown"] == 1
    held = _watched(region)
    assert held["watch"].pop("unread") is True
    assert held == before and asked == [] and _changes(region) == 0

    monkeypatch.setattr(retrieval, "search", real)
    assert watch_recheck.recheck(context, {"another-source"})["unchanged"] == 1
    assert _watched(region) == before and asked == []


def test_an_answer_that_lost_the_graph_arm_is_not_kept_for_reuse(region) -> None:
    ask = {"question": QUESTION}
    region["arm"].slow = True
    first = region["client"].post("/assistant/chat", json=ask).json()
    assert "kept_as" not in (first.get("reuse") or {})
    assert region["arm"].state.rows("SELECT 1 AS x FROM answer_reuse") == []

    region["arm"].slow = False
    kept = region["client"].post("/assistant/chat", json=ask).json()
    assert kept["reuse"]["kept_as"]
    assert answer_late.settle()
    region["arm"].slow = True
    again = region["client"].post("/assistant/chat", json=ask).json()
    assert again["reuse"]["hit"] is True


def _stream(client: TestClient, question: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    with client.stream("POST", "/assistant/chat/stream", json={"question": question}) as response:
        events = [json.loads(line[5:]) for line in response.iter_lines() if line[:5] == "data:"]
    steps = [event for event in events if event.get("type") == "step"]
    return steps, next(event["answer"] for event in events if event.get("type") == "answer")


def test_every_surface_says_the_graph_arm_was_skipped_and_nothing_otherwise(region) -> None:
    client, tools = region["client"], region["tools"]
    kb = tools.config.knowledge_base_id
    note = f"graph search skipped: over {LIMIT:g} s"

    def surfaces(question: str) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
        chat = client.post("/assistant/chat", json={"question": question}).json()
        steps, streamed = _stream(client, question + " now")
        asked = tools.ask_knowledge_base(kb, question + " today")
        told = [
            " ".join(str(step.get("detail")) for step in found)
            for found in (chat["steps"], steps, streamed["steps"], asked["steps"])
        ]
        found = [
            client.post("/search", json={"query": question}).json(),
            tools.search_context(kb, question),
            tools.search_context_batch(kb, [question]),
        ]
        return [chat, streamed, asked], told, found

    answers, told, found = surfaces("When do deploys freeze?")
    assert not any("skipped: over" in text for text in told)
    assert not any("arms_skipped" in payload for payload in [*answers, *found])

    region["arm"].slow = True
    answers, told, found = surfaces("Which day do deploys freeze?")
    clocked = found[0]["lineage"]["timing"]["arms_ms"]
    assert clocked["graph"] >= LIMIT * 900 and set(clocked) >= {"graph", "text"}
    assert all(note in text for text in told), told
    assert all(payload["arms_skipped"] == ["graph"] for payload in [*answers, *found])


def test_a_replay_waits_for_every_arm_and_fails_a_query_that_lost_one(region, monkeypatch) -> None:
    tools = region["tools"]
    replay = ReplayEngine(tools.searcher, tools.config.knowledge_base_id, graph=tools.graph)
    variant, query = Variant("B0", "corpus"), EvaluatedQuery("q1", "deploys freeze")
    fast = replay.replay_query(variant, query)
    region["arm"].slow = True
    slow = replay.replay_query(variant, query)
    assert not slow.failed and slow.ranked_ids == fast.ranked_ids and len(fast.arms) > 1

    monkeypatch.setattr(
        tools.searcher, "search_context", lambda *_a, **_k: {"arms_skipped": ["graph"]}
    )
    assert "graph" in replay.replay_query(variant, query).failed


def test_what_compares_two_searches_waits_for_every_arm(region, monkeypatch) -> None:
    tools, seen = region["tools"], []
    real = tools.searcher.search_context

    def search(*args: Any, **kwargs: Any) -> dict[str, Any]:
        seen.append(kwargs.get("complete", False))
        return real(*args, **kwargs)

    monkeypatch.setattr(tools.searcher, "search_context", search)
    tools.preview_retrieval(tools.config.knowledge_base_id, QUESTION)
    assert seen == [True, True]

    seen.clear()
    row = region["arm"].state.rows("SELECT id, sha256 FROM artifacts ORDER BY relative_path")[0]
    held = attachments.Attachment(
        "r1", "deploys.md", "docs", str(row["id"]), row["sha256"], "", "indexed"
    )
    monkeypatch.setattr(attachments, "resolve", lambda *_args: [held])
    request = AnswerRequest(question=QUESTION, attachments=["r1"])
    checked = attachments.confirm(region["context"], request, ["r1"], ask=lambda _request: {})
    assert checked["status"] == attachments.CONFIRMED and seen == [True]


def _sleeping(dsn: str) -> int:
    with pg_driver.connect(dsn, autocommit=True) as conn:
        found = conn.query(
            "SELECT count(*) FROM pg_stat_activity WHERE state = 'active' "
            "AND query LIKE '%pg_sleep%' AND pid <> pg_backend_pid()"
        ).fetchone()
    return int(found[0])


def test_the_graph_service_gets_the_limit_and_postgres_stops_the_statement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, region
) -> None:
    monkeypatch.setenv("TEST_GRAPH_TOKEN", "secret")
    monkeypatch.setattr(hybrid, "search_graph", region["arm"].real)
    tools = region["tools"]
    dsn = tools.engine.state.backend.dsn
    started: list[float] = []

    def candidates(self: SqlGraph, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        started.append(time.monotonic())
        self.rows.state.rows("SELECT pg_sleep(30)")
        return {}

    monkeypatch.setattr(SqlGraph, "search_candidates", candidates)
    config = copy.deepcopy(tools.config)
    config.graph.query_service_token_env = "TEST_GRAPH_TOKEN"
    service = TestClient(create_app(config, role="graph"))
    remote = GraphQueryClient("http://graph.internal:8765", "TEST_GRAPH_TOKEN", timeout_seconds=30)
    given: list[int] = []

    def post(_target: str, body: bytes, headers: dict[str, str], _timeout: float) -> tuple:
        given.append(int(headers["X-Pheasant-Remaining-Ms"]))
        answer = service.post("/internal/graph/query", content=body, headers=headers)
        return answer.status_code, answer.reason_phrase, answer.content

    monkeypatch.setattr(remote, "_post", post)
    monkeypatch.setattr(remote, "_target", lambda: ("http://graph.internal:8765/q", None))
    search = tools.searcher
    search.graph_arm_seconds = 1.5
    found = search.search_context(
        tools.config.knowledge_base_id, "deploys freeze", "hybrid", 5, graph=RemoteGraph(remote)
    )
    assert found["arms_skipped"] == ["graph"] and found["results"]
    assert started and given and all(0 < ms < 1500 for ms in given)
    assert _sleeping(dsn) == 0
