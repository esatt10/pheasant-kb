from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import commit_fence, reconcile_outbox
from pheasant.search.vector_resident import ResidentVectors, reading_at_least
from pheasant.services import ServiceContext, visibility
from pheasant.services.errors import InvalidRequest, SourceNotFound
from pheasant.services.visibility import PublicationPending
from pheasant.sync.engine import SyncEngine
from pheasant.sync.partitioned_queue import PartitionedNatsQueue
from pheasant.sync.partitions import PartitionOwnership
from pheasant.sync.queue import IndexTask, drain, queue_from_config
from tests.conftest import make_nats_queue_settings


def _config(root: Path, *, queue: bool = False) -> PheasantConfig:
    notes = root / "notes"
    notes.mkdir(parents=True, exist_ok=True)
    (notes / "a.md").write_text("# Alpha\n\nThe alpha note.\n", encoding="utf-8")
    raw: dict[str, Any] = {
        "pheasant": {
            "name": "visible",
            "defaults": "standalone",
            "state_path": str(root / "state"),
            "exports_path": str(root / "exports"),
            "workspace_root": str(root),
        },
        "sources": [{"name": "notes", "type": "document_folder", "path": str(notes)}],
    }
    if queue:
        raw["sync"] = {"queue": make_nats_queue_settings()}
    return PheasantConfig.model_validate(raw)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _context(engine: SyncEngine) -> ServiceContext:
    return ServiceContext(config=engine.config, state=engine.state, searcher=None, engine=engine)


def _wait(engine: SyncEngine, token: Any, timeout: float = 0) -> dict[str, Any]:
    clock = _Clock()
    return visibility.wait_for_visible(
        _context(engine), token, timeout_seconds=timeout, clock=clock, sleep=clock.sleep
    )


def test_a_write_is_received_until_a_pass_started_after_it_commits(tmp_path: Path) -> None:
    engine = SyncEngine(_config(tmp_path))
    try:
        engine.sync_source("notes", "incremental")
        token = visibility.issue(engine.state, "notes")
        assert token["token"] == f"notes:{token['seq']}"
        (tmp_path / "notes" / "b.md").write_text("# Beta\n\nNew.\n", encoding="utf-8")

        before = _wait(engine, token, timeout=5)
        assert before["visible"] is False and before["state"] == "received"
        assert before["timed_out"] is True
        assert before["sync"]["state"] in ("not_started", "finished")

        engine.sync_source("notes", "incremental")
        after = _wait(engine, token["token"])
        assert after["visible"] is True and after["state"] == "searchable"
        assert after["watermark"]["seq"] >= token["seq"]
        assert after["timed_out"] is False
    finally:
        engine.close()


def test_old_token_cannot_certify_a_cleared_source(tmp_path: Path) -> None:
    from pheasant.sync import graph_flush

    engine = SyncEngine(_config(tmp_path))
    try:
        context = _context(engine)
        token = visibility.issue(engine.state, "notes")
        with pytest.raises(PublicationPending):
            visibility.search_floor(context, token)
        engine.sync_source("notes", "incremental")
        assert _wait(engine, token)["visible"]
        graph_flush.clear_source(
            engine, "notes", commit_fence.FULL_RESUME_SCOPE.format(name="notes")
        )
        assert not engine.state.rows("SELECT id FROM chunks WHERE source_id='notes'")
        pending = _wait(engine, token)
        assert not pending["visible"] and pending["reason"] == "source_rebuilding"
        with pytest.raises(PublicationPending):
            visibility.search_floor(context, token)
        engine.sync_source("notes", "incremental")
        assert engine.state.rows("SELECT id FROM chunks WHERE source_id='notes'")
        assert _wait(engine, token)["visible"]
        visibility.search_floor(context, token)
    finally:
        engine.close()


def test_a_checkpoint_mid_pass_does_not_make_a_write_searchable(tmp_path: Path) -> None:
    engine = SyncEngine(_config(tmp_path))
    try:
        token = visibility.issue(engine.state, "notes")
        commit_fence.finish_source(
            engine.state, engine.config.knowledge_base_id, "notes", {}, visible=False
        )
        with commit_fence.source_pass(engine.state):
            commit_fence.finish_source(
                engine.state, engine.config.knowledge_base_id, "notes", {}, visible=False
            )
        assert _wait(engine, token)["visible"] is False
    finally:
        engine.close()


def test_a_queued_sync_covers_the_token_numbered_before_it_was_published(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, queue=True)
    engine = SyncEngine(config)
    try:
        queue = queue_from_config(config, engine.state)
        assert isinstance(queue, PartitionedNatsQueue)
        ownership = PartitionOwnership(engine.state, "indexer-t", busy=queue.busy)
        ownership.step()
        queue.ownership = ownership
        token = visibility.issue(engine.state, "notes")
        queue.publish(IndexTask(id="idx-notes", source_id="notes"))
        assert _wait(engine, token)["visible"] is False
        later = None

        def handle(task: Any) -> Any:
            nonlocal later
            later = visibility.issue(engine.state, "notes")
            return engine.apply_index_task(task)

        drain(queue, handle, max_tasks=1)
        queue.close()
        answer = _wait(engine, token)
        assert answer["visible"] is True
        assert answer["watermark"]["stream_seq"] >= 1
        assert _wait(engine, later)["visible"] is False
    finally:
        engine.close()


def test_tokens_are_refused_when_they_name_nothing(tmp_path: Path) -> None:
    engine = SyncEngine(_config(tmp_path))
    try:
        for bad in ("notes", "notes:x", "notes:0", {"source_id": "notes"}, 7):
            with pytest.raises(InvalidRequest):
                _wait(engine, bad)
        with pytest.raises(SourceNotFound):
            _wait(engine, "elsewhere:3")
    finally:
        engine.close()


class _Snapshot:
    def __init__(self, version: int) -> None:
        self.version = version
        self.live = 1


class _Table:
    def __init__(self, version: int) -> None:
        self.version = version


def test_a_search_holding_a_token_never_answers_from_an_older_resident_copy() -> None:
    resident = ResidentVectors(1 << 20, background=True)
    resident._snapshot = _Snapshot(3)  # type: ignore[assignment]
    resident._last_load = 0.0
    with reading_at_least(5):
        assert resident.search(_Table(3), [1.0, 0.0], 3) is None
    assert resident.held_version() == 3
    assert resident.catch_up(_Table(3), 3) is True


def test_catching_up_loads_out_of_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    loaded: list[int] = []
    resident = ResidentVectors(1 << 20, background=True)
    resident._snapshot = _Snapshot(3)  # type: ignore[assignment]
    monkeypatch.setattr(resident, "_load", lambda table, version: loaded.append(version))
    import time

    resident._last_load = time.monotonic()
    assert resident.catch_up(_Table(6), 6) is False
    deadline = time.monotonic() + 5
    while not loaded and time.monotonic() < deadline:
        time.sleep(0.01)
    assert loaded == [6]


@pytest.fixture
def region(tmp_path: Path) -> dict:
    config = _config(tmp_path)
    tools = PheasantTools(config)
    client = TestClient(create_app(config=_config(tmp_path)))
    return {"tools": tools, "client": client, "kb": config.knowledge_base_id}


def test_both_surfaces_answer_a_token_alike(region: dict) -> None:
    tools = region["tools"]
    synced = tools.sync_source(region["kb"], "notes")
    token = synced["visibility"]["token"]
    over_mcp = tools.wait_for_visible(region["kb"], token, timeout_seconds=0)
    response = region["client"].get(
        "/visibility/wait", params={"token": token, "timeout_seconds": 0}
    )
    assert response.status_code == 200, response.text
    over_http = response.json()
    for answer in (over_mcp, over_http):
        answer.pop("waited_seconds")
    assert over_mcp == over_http
    assert over_mcp["visible"] is True


def test_both_surfaces_refuse_a_bad_token_in_the_same_words(region: dict) -> None:
    with pytest.raises(InvalidRequest) as refused:
        region["tools"].wait_for_visible(region["kb"], "notes:none")
    response = region["client"].get("/visibility/wait", params={"token": "notes:none"})
    assert response.status_code == 422
    assert response.json()["detail"] == str(refused.value)


def test_pending_token_refuses_search_on_both_surfaces(region: dict) -> None:
    tools = region["tools"]
    tools.sync_source(region["kb"], "notes")
    token = visibility.issue(tools.engine.state, "notes")["token"]
    with pytest.raises(PublicationPending):
        tools.search_context(region["kb"], "alpha", visible_after=token)
    response = region["client"].post("/search", json={"query": "alpha", "visible_after": token})
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "PUBLICATION_PENDING"
    assert response.json()["retryable"] is True


def test_a_search_can_carry_a_token(region: dict) -> None:
    tools = region["tools"]
    token = tools.sync_source(region["kb"], "notes")["visibility"]["token"]
    hits = tools.search_context(region["kb"], "alpha", visible_after=token)
    assert hits["results"]
    response = region["client"].post("/search", json={"query": "alpha", "visible_after": token})
    assert response.status_code == 200, response.text


def _watching_links(engine: SyncEngine, monkeypatch: pytest.MonkeyPatch, token: Any) -> list:
    from pheasant.sync import enrich_passes

    seen: list[tuple[bool, list]] = []
    original = enrich_passes.link

    def link(engine_: Any, source: str, mode: str, changed: Any) -> bool:
        kb = engine_.config.knowledge_base_id
        mark = commit_fence.watermark(engine_.state, kb, source)
        owed = reconcile_outbox.owed(engine_.state, kb, source)
        seen.append((bool(mark and mark["seq"] >= token["seq"]), owed))
        return original(engine_, source, mode, changed)

    monkeypatch.setattr(enrich_passes, "link", link)
    return seen


def test_with_the_queue_a_change_is_searchable_before_it_is_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = SyncEngine(_config(tmp_path, queue=True))
    try:
        token = visibility.issue(engine.state, "notes")
        seen = _watching_links(engine, monkeypatch, token)
        with commit_fence.source_pass(engine.state):
            engine.sync_source("notes", "incremental")

        assert seen and seen[0][0] is True, "searchable before the links were drawn"
        assert [row["seq"] for row in seen[0][1]] == [token["seq"]], "and owing them"
        kb = engine.config.knowledge_base_id
        assert reconcile_outbox.owed(engine.state, kb, "notes") == [], "closed once linked"
        status = visibility.status(_context(engine), token)
        assert status["visible"] and status["links"] == {
            "catching_up": False,
            "oldest_seconds": None,
        }
    finally:
        engine.close()


def test_without_the_queue_links_come_first_and_nothing_is_owed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = SyncEngine(_config(tmp_path))
    try:
        token = visibility.issue(engine.state, "notes")
        seen = _watching_links(engine, monkeypatch, token)
        with commit_fence.source_pass(engine.state):
            engine.sync_source("notes", "incremental")

        assert seen == [(False, [])], "standalone links, then publishes once"
        assert _wait(engine, token)["visible"] is True
        rows = engine.state.rows("SELECT COUNT(*) AS n FROM reconcile_outbox")
        assert int(rows[0]["n"]) == 0
    finally:
        engine.close()


def test_links_owed_by_a_failed_pass_show_as_catching_up_until_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.services import inventory_detail
    from pheasant.sync import enrich_passes

    engine = SyncEngine(_config(tmp_path, queue=True))
    context = _context(engine)
    kb = engine.config.knowledge_base_id
    try:
        token = visibility.issue(engine.state, "notes")
        original = enrich_passes.link

        def broken(*_args: Any) -> None:
            raise RuntimeError("linking died")

        monkeypatch.setattr(enrich_passes, "link", broken)
        with commit_fence.source_pass(engine.state), pytest.raises(RuntimeError):
            engine.sync_source("notes", "incremental")

        status = visibility.status(context, token)
        assert status["visible"] is True, "the text is searchable"
        assert status["links"]["catching_up"] is True, "and says its links are not all in"
        detail = inventory_detail.document(context, "a.md")
        assert detail["links_catching_up"] == ["notes"]
        assert inventory_detail.links(context, inventory_detail.LinksRequest())["catching_up"] == [
            "notes"
        ]

        modes: list[str] = []

        expected = reconcile_outbox.owed(engine.state, kb, "notes")[0]["changed"]
        assert expected

        def recorded(engine_: Any, source: str, mode: str, changed: Any) -> bool:
            modes.append(mode)
            assert set(expected) <= changed
            return original(engine_, source, mode, changed)

        monkeypatch.setattr(enrich_passes, "link", recorded)
        with commit_fence.source_pass(engine.state):
            engine.sync_source("notes", "incremental")
        assert modes == ["incremental"], "the owed pass runs, though nothing changed"
        assert reconcile_outbox.owed(engine.state, kb, "notes") == []
        assert visibility.status(context, token)["links"]["catching_up"] is False
    finally:
        engine.close()


def test_partial_link_failure_preserves_debt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from pheasant.sync import enrich_passes

    engine = SyncEngine(_config(tmp_path, queue=True))
    try:
        token = visibility.issue(engine.state, "notes")

        def unavailable(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError("entity registry unavailable")

        with monkeypatch.context() as patch, commit_fence.source_pass(engine.state):
            patch.setattr(enrich_passes.entity_registry, "link_source", unavailable)
            engine.sync_source("notes", "incremental")
        status = visibility.status(_context(engine), token)
        assert status["visible"] and status["links"]["catching_up"]
        with commit_fence.source_pass(engine.state):
            engine.sync_source("notes", "incremental")
        assert not visibility.status(_context(engine), token)["links"]["catching_up"]
    finally:
        engine.close()


def test_idle_recovery_checks_ownership_and_manifest_without_resync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.sync import enrich_passes, link_recovery
    from pheasant.sync.partitions import partition_of

    engine = SyncEngine(_config(tmp_path, queue=True))
    state, kb = engine.state, engine.config.knowledge_base_id
    owner = PartitionOwnership(state, "link-owner")
    try:
        owner.step()
        token = visibility.issue(state, "notes")
        with monkeypatch.context() as patch:
            patch.setattr(enrich_passes, "link", lambda *args: False)
            engine.sync_source("notes", "incremental")
        before = commit_fence.watermark(state, kb, "notes")
        assert _wait(engine, token)["links"]["catching_up"]
        assert link_recovery.pending(state, kb, owner) is None
        task = link_recovery.pending(state, kb, owner, age=0)
        assert task is not None
        with monkeypatch.context() as patch:
            patch.setattr(state, "get_manifest", lambda name: {"changed": True})
            assert engine.apply_index_task(task).status == "skipped"
        assert reconcile_outbox.owed(state, kb, "notes")
        assert engine.apply_index_task(task).status == "healthy"
        assert engine.apply_index_task(task).status == "skipped"
        assert not _wait(engine, token)["links"]["catching_up"]
        assert commit_fence.watermark(state, kb, "notes") == before
        commit_fence.take_over(state, partition_of(kb, "notes"), "new-owner")
        with pytest.raises(commit_fence.FencedOut):
            engine.apply_index_task(task)
    finally:
        owner.stop()
        engine.close()


def test_fenced_lane_can_publish_before_any_link_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.sync import enrich_passes, link_recovery
    from pheasant.sync.partitions import partition_of

    config = _config(tmp_path, queue=True)
    config.sync.concurrency.index_lanes = 4
    engine = SyncEngine(config, defer_persisted_graph_load=True)
    state, kb = engine.state, config.knowledge_base_id
    owner = PartitionOwnership(state, "link-owner")
    monkeypatch.setenv("PHEASANT_INDEPENDENT_LINKS", "1")
    try:
        owner.step()
        token = visibility.issue(state, "notes")
        task = IndexTask(id="queued", source_id="notes", mode="full", payload={})
        fence = owner.fence(partition_of(kb, "notes"))
        commit_fence.stamp(task.payload, fence, commit_fence.Mark(token["seq"], 17))
        with monkeypatch.context() as patch:
            patch.setattr(enrich_passes, "link", lambda *args: pytest.fail("inline link"))
            assert engine.apply_index_task(task).indexed_artifacts
            token = visibility.issue(state, "notes")
            follow = IndexTask(id="follow", source_id="notes", mode="incremental", payload={})
            commit_fence.stamp(follow.payload, fence, commit_fence.Mark(token["seq"], 18))
            assert not engine.apply_index_task(follow).indexed_artifacts
        receipt = _wait(engine, token)
        assert receipt["visible"] and receipt["links"]["catching_up"]
        pending = link_recovery.pending(state, kb, owner, age=0)
        assert pending
        rows = engine.graph_store.rows
        original = enrich_passes.link

        def race(*args):
            complete = original(*args)
            changed = [("other", {"type": "document"}), ("stale", {"type": "note"})]
            rows.apply_delta(kb, node_upserts=changed)
            engine.graph_builder.upsert_node("stale", "document", "Stale", {})
            return complete

        with monkeypatch.context() as patch:
            patch.setattr(enrich_passes, "link", race)
            assert engine.apply_index_task(pending).status == "skipped"
        assert _wait(engine, token)["links"]["catching_up"]
        [kept] = state.rows("SELECT type FROM graph_nodes WHERE kb_id=? AND node_id='stale'", (kb,))
        assert kept["type"] == "note"
        assert engine.apply_index_task(pending).status == "healthy"
        assert state.rows("SELECT 1 FROM graph_nodes WHERE kb_id=? AND node_id='other'", (kb,))
        assert not _wait(engine, token)["links"]["catching_up"]
        assert _wait(engine, token)["watermark"] == receipt["watermark"]
    finally:
        owner.stop()
        engine.close()


def test_idle_recovery_rotates_past_a_failing_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.sync import enrich_passes, link_recovery

    config = _config(tmp_path, queue=True)
    second = tmp_path / "other"
    second.mkdir()
    (second / "b.md").write_text("# Other\n\nTest.\n", encoding="utf-8")
    config.sources.append(replace(config.sources[0], name="other", path=second))
    engine = SyncEngine(config)
    owner = PartitionOwnership(engine.state, "recover-owner")
    try:
        owner.step()
        monkeypatch.setattr(enrich_passes, "link", lambda *args: False)
        for source in ("notes", "other"):
            visibility.issue(engine.state, source)
            engine.sync_source(source, "incremental")
        first = link_recovery.pending(engine.state, config.knowledge_base_id, owner, age=0)
        assert first and first.source_id == "notes"
        assert engine.apply_index_task(first).status == "degraded"
        other = link_recovery.pending(
            engine.state, config.knowledge_base_id, owner, age=0, after=first.source_id
        )
        assert other and other.source_id == "other"
        assert reconcile_outbox.lag(engine.state, config.knowledge_base_id)["pending"] == 2
    finally:
        owner.stop()
        engine.close()


def test_a_serving_indexer_recovers_the_links_of_a_private_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pheasant.persistence import private_scope, workspace_scope
    from pheasant.sync import enrich_passes, link_recovery

    monkeypatch.setenv("PHEASANT_INDEPENDENT_LINKS", "1")
    config = _config(tmp_path, queue=True)
    config.storage.row_security = True
    config.sync.concurrency.index_lanes = 4
    engine = SyncEngine(config)
    state, kb = engine.state, config.knowledge_base_id
    owner = PartitionOwnership(state, "private-owner")
    offered: list[IndexTask] = []
    found = threading.Event()

    class Lanes:
        def run(self) -> None:
            found.wait(15)

        def offer_recovery(self, task: IndexTask, work: Any, *, concurrent: bool) -> bool:
            offered.append(task)
            found.set()
            return True

    try:
        owner.step()
        private_scope.mark(state, kb_id=kb, source_id="notes", path_prefix="", owner="dana@x.test")
        private_scope.restamp(state, source_ids=["notes"])
        visibility.issue(state, "notes")
        with monkeypatch.context() as patch:
            patch.setattr(enrich_passes, "link", lambda *args: False)
            engine.sync_source("notes", "incremental")
        workspace_scope.serve_requests()
        assert not state.rows("SELECT 1 FROM sources WHERE id='notes'")
        link_recovery.run(Lanes(), SimpleNamespace(ownership=owner), None, engine)
        assert [task.source_id for task in offered][:1] == ["notes"]
    finally:
        workspace_scope.REGION.serving = False
        owner.stop()
        engine.close()


def test_two_unlinked_syncs_at_one_write_position_keep_both_inputs(tmp_path: Path) -> None:
    from pheasant.sync import reconcile

    engine = SyncEngine(_config(tmp_path, queue=True))
    try:
        state, kb = engine.state, engine.config.knowledge_base_id
        mark = commit_fence.Mark(41, 0)
        for doc in ("first", "second"):
            payload = {"mode": "incremental", "changed": [doc], "manifest_sha256": doc}
            with state.conn:
                reconcile_outbox.enqueue(state, kb, "notes", mark, payload)
        rows = reconcile_outbox.owed(state, kb, "notes")
        assert len(rows) == 1 and rows[0]["manifest_sha256"] == "second"
        mode, inputs = reconcile.link_inputs("incremental", set(), rows)
        assert mode == "full" or inputs == {"first", "second"}
        reconcile_outbox.complete(state, kb, "notes", 41)
        with state.conn:
            reconcile_outbox.enqueue(state, kb, "notes", mark, payload)
        assert reconcile_outbox.owed(state, kb, "notes")[0]["changed"] == ["second"]
    finally:
        engine.close()


def test_link_replay_leaves_newer_publication_pending(tmp_path: Path) -> None:
    from pheasant.sync import reconcile

    engine = SyncEngine(_config(tmp_path, queue=True))
    try:
        kb = engine.config.knowledge_base_id
        for seq in (41, 42, 43):
            with engine.state.conn:
                reconcile_outbox.enqueue(engine.state, kb, "notes", commit_fence.Mark(seq, 0), {})
        reconcile.linked(engine, "notes", 42)
        reconcile.linked(engine, "notes", 42)
        pending = reconcile_outbox.owed(engine.state, kb, "notes")
        assert [row["seq"] for row in pending] == [43]
    finally:
        engine.close()


def test_report_receipt_on_both_transports_and_after_removal(region, monkeypatch):
    from pheasant.security.identity import Identity, bind_identity, reset_identity
    from pheasant.services import artifacts
    from pheasant.services.errors import ArtifactNotFound
    from tests.test_mutation_latency import _fleet, _project

    tools, client, kb = region["tools"], region["client"], region["kb"]
    engine = tools.engine
    engine.config.artifacts.index_on_save = True
    context = _fleet(engine, monkeypatch)

    def both(receipt, expected):
        token = receipt["token"]
        mcp = tools.wait_for_visible(kb, token, timeout_seconds=0)
        http = client.get("/visibility/wait", params={"token": token, "timeout_seconds": 0})
        assert http.status_code == 200, http.text
        for answer in (http.json(), mcp):
            assert answer["token"] == receipt
            assert answer["state"] == expected
            assert answer["visible"] == (expected == "searchable")

    saved = artifacts.save(
        context, artifacts.SaveRequest(title="My report", markdown="quartzsignal")
    )
    token = saved["visibility"]
    both(token, "received")
    _project(engine)
    both(token, "searchable")
    other = bind_identity(Identity("other", "personal_key"))
    try:
        with pytest.raises(ArtifactNotFound):
            visibility.status(context, token)
    finally:
        reset_identity(other)
    deleted = artifacts.delete(context, saved["id"])["visibility"]
    both(token, "superseded")
    both(deleted, "received")
    _project(engine)
    both(deleted, "removed")
    with pytest.raises(PublicationPending):
        visibility.search_floor(context, deleted)


def test_degraded_report_is_not_rescued_by_later_sync(loaded_config, monkeypatch):
    from pheasant.services import artifacts
    from pheasant.sync import artifact_projection
    from tests.test_mutation_latency import _fleet

    loaded_config.artifacts.index_on_save = True
    engine = SyncEngine(loaded_config, defer_persisted_graph_load=True)
    try:
        context = _fleet(engine, monkeypatch)
        saved = artifacts.save(
            context, artifacts.SaveRequest(title="Missing", markdown="quartzsignal")
        )
        _, _, tasks, _ = artifact_projection.apply(engine)
        artifact_projection.acknowledge(engine, tasks)
        engine.sync_source("artifacts", "full")
        assert artifacts.get(context, saved["id"])["index_status"] == "indexed"
        answer = visibility.wait_for_visible(context, saved["visibility"], timeout_seconds=0)
        assert answer["state"] == "failed" and not answer["visible"] and not answer["timed_out"]
    finally:
        engine.close()


def test_report_reader_checks_lance_and_exact_page_after_later_sync(loaded_config, monkeypatch):
    from types import SimpleNamespace

    from pheasant.search.vector_store import build_vector_store
    from pheasant.services import artifacts
    from tests.test_mutation_latency import _fleet, _project

    loaded_config.artifacts.index_on_save = True
    pytest.importorskip("lancedb", reason="the vector extra is optional")
    loaded_config.search.embeddings.enabled = True
    loaded_config.search.embeddings.provider = "stub"
    loaded_config.search.embeddings.dimensions = 64
    loaded_config.search.vector_store.provider = "lancedb"
    engine = SyncEngine(loaded_config, defer_persisted_graph_load=True)
    try:
        reader = build_vector_store(loaded_config)
        context = replace(_fleet(engine, monkeypatch), searcher=SimpleNamespace(vector=reader))
        saved = artifacts.save(
            context, artifacts.SaveRequest(title="Verify", markdown="quartzsignal")
        )
        token = saved["visibility"]
        _project(engine)
        ids = {
            row["id"]
            for row in engine.state.rows("SELECT id FROM chunks WHERE source_id='artifacts'")
        }
        with monkeypatch.context() as patch:
            patch.setattr(reader, "covers", lambda version: False)
            assert not visibility.status(context, token)["visible"]
        assert visibility.status(context, token)["visible"]
        assert ids and ids.issubset(dict(reader.all_vectors()))
        removed = artifacts.delete(context, saved["id"])["visibility"]
        _project(engine)
        with monkeypatch.context() as patch:
            patch.setattr(reader, "covers", lambda version: False)
            assert visibility.status(context, removed)["state"] == "received"
        assert visibility.status(context, removed)["state"] == "removed"
        assert ids.isdisjoint(dict(reader.all_vectors()))
        next_report = artifacts.save(
            context, artifacts.SaveRequest(title="Later", markdown="second")
        )
        _project(engine)
        assert visibility.status(context, next_report["visibility"])["visible"]
        assert visibility.status(context, token)["state"] == "superseded"
    finally:
        engine.close()
