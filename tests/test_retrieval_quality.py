"""Retrieval quality per knowledge base: one status, scoped questions, durable runs.

The Quality page answered "no report" for every pooled knowledge base and for
every region that had not yet collected enough questions, so nobody could tell
"off" from "collecting" from "broken". These tests hold the pieces that fix it:

* the status says one state with a reason and a next step;
* a pooled knowledge base's questions are the ledger rows tagged with it, and
  the configured one stops counting them once a pooled one exists;
* a batch someone asked for is a row the scheduler beat finishes if the
  process that started it stops.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pheasant.evaluation import scope as evaluation_scope
from pheasant.evaluation import store as evaluation_store
from pheasant.evaluation.replay import ReplayEngine
from pheasant.evaluation.scope import EvaluationScope
from pheasant.services import retrieval_quality
from pheasant.sync.log_queue import write_events
from pheasant.telemetry.interactions import InteractionEvent
from tests.test_evaluation_batch import _engine, _seed, _write_config


def _recent(seconds: int) -> str:
    then = datetime.now(UTC) - timedelta(seconds=seconds)
    return then.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _questions(state: Any, count: int, *, tag: str | None = None, offset: int = 0) -> None:
    write_events(
        state,
        [
            InteractionEvent(
                kb_id="kb",
                operation="/assistant/chat",
                modality="ui",
                principal="user:ada",
                session_id="s1",
                trace_id=f"{offset + index + 1:032x}",
                span_id=f"{offset + index + 1:016x}",
                started_at=_recent(60 + index),
                status="ok",
                duration_ms=5.0,
                query_text=f"question {offset + index}",
                result_count=1,
                attributes={"knowledge_base": tag} if tag else {},
            )
            for index in range(count)
        ],
    )


@pytest.fixture()
def engine(tmp_path: Path):
    retrieval_quality.forget_counts()
    engine = _engine(tmp_path)
    try:
        yield engine
    finally:
        engine.close()
        retrieval_quality.forget_counts()


# --------------------------------------------------------------------------
# Whose questions are whose
# --------------------------------------------------------------------------


def test_with_no_pooled_knowledge_base_the_ledger_clause_is_unchanged() -> None:
    plain = EvaluationScope(kb_id="kb", configured="kb")
    assert evaluation_scope.ledger_clause("kb", plain) == (["kb_id=?"], ["kb"])
    # And with no scope active at all, every reader is what it was.
    assert evaluation_scope.ledger_clause("kb") == (["kb_id=?"], ["kb"])


def test_a_pooled_knowledge_base_counts_only_its_own_tagged_questions(engine: Any) -> None:
    _questions(engine.state, 3)
    _questions(engine.state, 2, tag="team", offset=10)

    pooled = EvaluationScope(kb_id="team", configured="kb", source_names=["team~docs"])
    configured = EvaluationScope(kb_id="kb", configured="kb", exclude_sources=["team~docs"])
    alone = EvaluationScope(kb_id="kb", configured="kb")

    assert evaluation_scope.count_questions(engine.state, pooled) == 2
    # Once a pooled knowledge base exists, the configured one leaves its rows out.
    assert evaluation_scope.count_questions(engine.state, configured) == 3
    # With none, it counts every row, as before.
    assert evaluation_scope.count_questions(engine.state, alone) == 5


def test_a_question_with_no_results_or_outside_the_window_is_not_counted(engine: Any) -> None:
    _questions(engine.state, 2)
    write_events(
        engine.state,
        [
            InteractionEvent(
                kb_id="kb",
                operation="/search",
                modality="ui",
                principal="user:ada",
                session_id="s1",
                trace_id=f"{99:032x}",
                span_id=f"{99:016x}",
                started_at=_recent(30),
                status="ok",
                duration_ms=1.0,
                query_text="nothing found",
                result_count=0,
            )
        ],
    )
    scope = EvaluationScope(kb_id="kb", configured="kb")
    assert evaluation_scope.count_questions(engine.state, scope) == 2
    assert evaluation_scope.count_questions(engine.state, scope, since=_recent(-60)) == 0


def test_a_replay_merges_the_scope_into_each_variant_exclusions() -> None:
    replay = ReplayEngine.__new__(ReplayEngine)
    replay.artifact_sources = ["artifacts"]
    replay.scope_excludes = ["team~docs"]
    memory_off = SimpleNamespace(memory_results="off")
    memory_on = SimpleNamespace(memory_results="on")
    assert replay._excluded(memory_off) == ["team~docs", "artifacts"]
    assert replay._excluded(memory_on) == ["team~docs"]
    # With no scope, a variant excludes exactly what it always did.
    replay.scope_excludes = []
    assert replay._excluded(memory_off) == ["artifacts"]
    assert replay._excluded(memory_on) is None


# --------------------------------------------------------------------------
# One status, with a reason and a next step
# --------------------------------------------------------------------------


def _context(engine: Any) -> Any:
    from pheasant.services import ServiceContext

    return ServiceContext(config=engine.config, state=engine.state, searcher=None)


def _status(engine: Any) -> dict[str, Any]:
    return retrieval_quality.status(_context(engine))


def test_a_new_knowledge_base_is_collecting_and_says_how_many_of_how_many(
    tmp_path: Path,
) -> None:
    retrieval_quality.forget_counts()
    engine = _engine(tmp_path, proof={"minimum_eligible_queries": 5})
    try:
        _questions(engine.state, 2)
        payload = _status(engine)
        assert payload["state"] == "collecting"
        assert (payload["questions"], payload["needed"]) == (2, 5)
        assert "2 of 5" in payload["reason"]
        assert payload["next_step"]
    finally:
        engine.close()
        retrieval_quality.forget_counts()


def test_enough_questions_and_no_report_is_due(engine: Any) -> None:
    _questions(engine.state, 3)
    payload = _status(engine)
    assert payload["state"] == "due"
    assert payload["knowledge_base"] == "kb"
    assert payload["next_step"]


def test_switched_off_with_no_report_is_off_and_still_offers_a_batch(tmp_path: Path) -> None:
    retrieval_quality.forget_counts()
    engine = _engine(tmp_path, enabled=False)
    try:
        payload = _status(engine)
        assert payload["state"] == "off"
        assert payload["enabled"] is False
        assert "run one batch" in payload["next_step"]
    finally:
        engine.close()
        retrieval_quality.forget_counts()


def test_a_request_not_yet_started_is_queued_then_failed_after_three_tries(engine: Any) -> None:
    evaluation_store.request_run(
        engine.state, "kb", now="2026-01-01T00:00:00Z", mode="current_state", as_of=None
    )
    assert _status(engine)["state"] == "queued"

    for _ in range(evaluation_store.REQUEST_ATTEMPT_LIMIT):
        evaluation_store.note_attempt(engine.state, "kb", "boom")
    payload = _status(engine)
    assert payload["state"] == "failed"
    assert "boom" in payload["reason"]
    # A request that has used its tries is no longer pending for the beat.
    assert evaluation_store.pending_requests(engine.state) == []


def test_a_finished_batch_is_ready_and_settles_its_request(engine: Any) -> None:
    import pheasant.evaluation as evaluation

    _seed(engine)
    kb_id = retrieval_quality.start(_context(engine), force=True)
    assert kb_id == "kb"
    assert evaluation_store.pending_request(engine.state, "kb") is not None

    outcome = evaluation.run(engine, force=True, knowledge_base=kb_id)
    assert outcome.skipped_reason is None
    assert evaluation_store.pending_request(engine.state, "kb") is None
    assert _status(engine)["state"] == "ready"


# --------------------------------------------------------------------------
# Durable requests
# --------------------------------------------------------------------------


def test_asking_twice_keeps_one_request_with_fresh_tries(engine: Any) -> None:
    store = engine.state
    evaluation_store.request_run(
        store, "kb", now="2026-01-01T00:00:00Z", mode="current_state", as_of=None
    )
    evaluation_store.note_attempt(store, "kb", "first")
    evaluation_store.request_run(
        store,
        "kb",
        now="2026-01-02T00:00:00Z",
        mode="historical",
        as_of="2026-01-01T00:00:00Z",
        force=True,
    )
    pending = evaluation_store.pending_requests(store)
    assert len(pending) == 1
    assert pending[0]["attempts"] == 0
    assert pending[0]["mode"] == "historical"
    assert pending[0]["force"] is True

    evaluation_store.note_attempt(store, "kb", "only noted", count=False)
    assert evaluation_store.pending_request(store, "kb")["attempts"] == 0
    evaluation_store.settle_request(store, "kb")
    assert evaluation_store.pending_request(store, "kb") is None


def test_the_beat_finishes_a_request_whose_process_went_away(engine: Any) -> None:
    from pheasant.sync.scheduler import SchedulerService

    _seed(engine)
    evaluation_store.request_run(
        engine.state, "kb", now="2026-01-01T00:00:00Z", mode="current_state", as_of=None
    )
    beat = SimpleNamespace(engine=engine)
    SchedulerService._evaluation_requests(beat, engine.config.evaluation)

    assert evaluation_store.pending_request(engine.state, "kb") is None
    runs = evaluation_store.list_runs(engine.state, "kb", limit=5)
    assert runs and runs[0]["status"] in {"completed", "truncated"}


def test_the_beat_leaves_a_fresh_request_to_the_thread_that_made_it(engine: Any) -> None:
    from pheasant.evaluation.contracts import utc_now
    from pheasant.sync.scheduler import SchedulerService

    evaluation_store.request_run(
        engine.state, "kb", now=utc_now(), mode="current_state", as_of=None
    )
    beat = SimpleNamespace(engine=engine)
    SchedulerService._evaluation_requests(beat, engine.config.evaluation)

    request = evaluation_store.pending_request(engine.state, "kb")
    assert request is not None
    assert request["attempts"] == 0


def test_http_and_mcp_report_the_same_state(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from pheasant.api.app import create_app
    from pheasant.mcp_server.tools import PheasantTools

    retrieval_quality.forget_counts()
    config, path = _write_config(tmp_path)
    app = create_app(config, config_path=str(path))
    with TestClient(app) as client:
        _questions(app.state.engine.state, 3)
        over_http = client.get("/evaluation/status").json()
    tools = PheasantTools(config)
    try:
        over_mcp = tools.get_evaluation_status("kb")
    finally:
        tools.state.close()
    for key in ("state", "reason", "next_step", "knowledge_base", "questions", "needed"):
        assert over_http[key] == over_mcp[key], key
    assert over_http["state"] == "due"
