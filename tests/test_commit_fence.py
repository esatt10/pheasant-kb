"""Fenced, sequenced commits (`persistence/commit_fence.py`).

The proposal's largest risk is two writers on one partition during failover.
These hold the mitigation on a real Postgres: a takeover bumps the epoch,
every commit transaction re-reads it and aborts when stale, the takeover
waits for a commit already in flight, and the watermark a reader trusts moves
with the manifest, forward only.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.persistence import commit_fence
from pheasant.persistence.commit_fence import Fence, FencedOut, Mark
from pheasant.persistence.graph_rows import GraphRowStore
from pheasant.persistence.state_store import StateStore
from pheasant.sync.engine import SyncEngine


@pytest.fixture()
def state():
    store = StateStore()
    store.upsert_knowledge_base("kb", "kb", None, "cfg", "2026-12-14T00:00:00+00:00")
    store.upsert_source("docs", "kb", "docs", "document_folder", "/x", True, {})
    store.conn.commit()
    try:
        yield store
    finally:
        store.close()


def _chunk_write(state: StateStore, artifact: str) -> None:
    row = {
        "id": artifact,
        "source_id": "docs",
        "type": "file",
        "path": f"/x/{artifact}",
        "relative_path": artifact,
        "mime_type": "text/markdown",
        "size_bytes": 3,
        "sha256": "abc",
        "mtime": 0.0,
        "git_branch": None,
        "git_commit": None,
        "last_indexed_at": "2026-12-14T00:00:00+00:00",
        "status": "indexed",
        "acl": None,
    }
    state.replace_artifact_chunks(row, [])


def _holding(fence: Fence | None):
    return commit_fence.adopt(
        {commit_fence.PAYLOAD_KEY: {"fence": fence.as_dict() if fence else None, "mark": None}}
    )


def test_a_writer_whose_partition_was_taken_over_cannot_commit(state):
    first = commit_fence.take_over(state, 7, "indexer-a")
    with _holding(first):
        _chunk_write(state, "a.md")
    second = commit_fence.take_over(state, 7, "indexer-b")
    assert second.epoch == first.epoch + 1

    with _holding(first), pytest.raises(FencedOut, match="partition 7"):
        _chunk_write(state, "b.md")
    rows = GraphRowStore(state)
    with _holding(first), pytest.raises(FencedOut):
        rows.apply_delta("kb", node_upserts=[("file:docs:b.md", {"type": "file"})])
    with _holding(first), pytest.raises(FencedOut):
        commit_fence.finish_source(state, "kb", "docs", {"artifacts": {}})

    # Nothing the stale writer tried reached the store.
    assert not state.rows("SELECT 1 FROM artifacts WHERE id='b.md'")
    assert rows.get_node("kb", "file:docs:b.md") is None
    assert not state.rows("SELECT 1 FROM manifests WHERE source_name='docs'")
    # The new owner commits.
    with _holding(second):
        _chunk_write(state, "b.md")
        rows.apply_delta("kb", node_upserts=[("file:docs:b.md", {"type": "file"})])
    assert rows.get_node("kb", "file:docs:b.md") is not None


def test_a_takeover_waits_for_a_commit_already_in_flight(state):
    first = commit_fence.take_over(state, 3, "indexer-a")
    entered, release = threading.Event(), threading.Event()
    outcome: dict[str, object] = {}

    def slow_commit() -> None:
        writer = StateStore()
        try:
            with _holding(first), writer.conn:
                commit_fence.check(writer)
                entered.set()
                release.wait(10)
                writer.conn.execute(
                    "INSERT INTO manifests(source_name,payload_json,updated_at) VALUES(?,?,?)",
                    ("late", "{}", "now"),
                )
            outcome["committed"] = True
        except Exception as exc:  # pragma: no cover - reported below
            outcome["error"] = exc
        finally:
            writer.close()

    def takeover() -> None:
        other = StateStore()
        try:
            outcome["took_over_at"] = time.monotonic()
            outcome["fence"] = commit_fence.take_over(other, 3, "indexer-b")
            outcome["took_over_done"] = time.monotonic()
        finally:
            other.close()

    commit = threading.Thread(target=slow_commit)
    commit.start()
    assert entered.wait(10)
    taker = threading.Thread(target=takeover)
    taker.start()
    time.sleep(0.5)
    assert "fence" not in outcome, "the takeover did not wait for the commit holding the row"
    release.set()
    commit.join(10)
    taker.join(10)
    assert outcome.get("committed") is True
    assert outcome["fence"].epoch == first.epoch + 1
    assert state.rows("SELECT 1 FROM manifests WHERE source_name='late'")


def test_first_graph_write_rechecks_empty_after_competing_commit(state, monkeypatch):
    """Another writer publishes the shared root just before we take the KB lock."""
    rows = GraphRowStore(state)
    write = rows._write
    root = "knowledge_base:kb"

    def competing_commit(*args, **kwargs):
        other = StateStore()
        try:
            GraphRowStore(other).apply_delta("kb", node_upserts=[(root, {"type": "kb"})])
        finally:
            other.close()
        return write(*args, **kwargs)

    monkeypatch.setattr(rows, "_write", competing_commit)
    rows.apply_delta("kb", node_upserts=[(root, {"type": "kb", "label": "new"})])
    stored = state.rows("SELECT node_fold, nodes FROM graph_generations WHERE kb_id='kb'")[0]
    assert int(stored["nodes"]) == 1
    assert str(stored["node_fold"]) == rows.recompute_folds("kb")["node_fold"]


def test_concurrent_writers_keep_the_generation_fold_exact(state):
    """Two writers replacing one shared row must not fold it out twice."""

    rows = GraphRowStore(state)
    rows.apply_delta("kb", node_upserts=[("knowledge_base:kb", {"type": "knowledge_base"})])
    barrier = threading.Barrier(4)

    def write(name: str) -> None:
        store = StateStore()
        own = GraphRowStore(store)
        try:
            barrier.wait()
            for index in range(15):
                own.apply_delta(
                    "kb",
                    node_upserts=[
                        ("knowledge_base:kb", {"type": "knowledge_base", "by": name, "n": index}),
                        (f"file:{name}:{index}.md", {"type": "file"}),
                    ],
                    edge_upserts=[
                        ("knowledge_base:kb", f"file:{name}:{index}.md", 0, {"type": "contains"})
                    ],
                )
        finally:
            store.close()

    threads = [threading.Thread(target=write, args=(f"s{i}",)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    stored = state.rows("SELECT node_fold, edge_fold, nodes, edges FROM graph_generations")[0]
    expected = rows.recompute_folds("kb")
    assert (str(stored["node_fold"]), str(stored["edge_fold"])) == (
        expected["node_fold"],
        expected["edge_fold"],
    )
    assert (int(stored["nodes"]), int(stored["edges"])) == rows.recount("kb") == (61, 60)


def test_the_watermark_moves_with_the_manifest_and_never_back(state):
    state.rows("SELECT 1")  # migrated
    GraphRowStore(state).apply_delta("kb", node_upserts=[("knowledge_base:kb", {"type": "kb"})])
    assert commit_fence.watermark(state, "kb", "docs") is None
    for seq in (5, 3, 9):
        token = commit_fence.MARK.set(Mark(seq, stream_seq=seq * 10))
        try:
            commit_fence.finish_source(state, "kb", "docs", {"n": seq}, lance_version=seq)
        finally:
            commit_fence.MARK.reset(token)
    mark = commit_fence.watermark(state, "kb", "docs")
    assert (mark["seq"], mark["stream_seq"], mark["lance_version"]) == (9, 90, 9)
    # The generation row records it too: a knowledge base's watermark is the
    # set of its sources'.
    seqs = state.rows("SELECT source_seqs FROM graph_generations WHERE kb_id='kb'")[0]
    assert '"docs": 9' in str(seqs["source_seqs"])
    # A mid-sync checkpoint and a pass nobody marked move nothing.
    token = commit_fence.MARK.set(Mark(50))
    try:
        commit_fence.finish_source(state, "kb", "docs", {"n": 50}, visible=False)
    finally:
        commit_fence.MARK.reset(token)
    commit_fence.finish_source(state, "kb", "docs", {"n": 51})
    assert commit_fence.watermark(state, "kb", "docs")["seq"] == 9


def test_tokens_are_ordered_and_current_seq_follows_them(state):
    before = commit_fence.current_seq(state)
    first, second = commit_fence.issue(state), commit_fence.issue(state)
    assert before < first < second == commit_fence.current_seq(state)


def test_an_in_process_sync_covers_every_token_issued_before_it(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.md").write_text("# A\n\nfirst\n", encoding="utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "visible",
                "defaults": "standalone",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "sources": [{"name": "docs", "type": "document_folder", "path": str(workspace)}],
        }
    )
    engine = SyncEngine(config)
    try:
        (Path(workspace) / "b.md").write_text("# B\n", encoding="utf-8")
        token = commit_fence.issue(engine.state)
        engine.sync_source("docs", "incremental")
        mark = commit_fence.watermark(engine.state, engine.config.knowledge_base_id, "docs")
        assert mark is not None and mark["seq"] >= token
        later = commit_fence.issue(engine.state)
        assert mark["seq"] < later  # a write after the sync is not yet covered
    finally:
        engine.close()


def test_renew_reports_partitions_lost_to_a_takeover(state):
    mine = [commit_fence.take_over(state, p, "indexer-a") for p in (1, 2)]
    commit_fence.take_over(state, 2, "indexer-b")
    assert commit_fence.renew(state, mine) == [2]
    commit_fence.release(state, mine[:1])
    assert {row["partition"]: row["owner"] for row in commit_fence.owners(state)} == {
        1: None,
        2: "indexer-b",
    }
