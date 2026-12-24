from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from pheasant.search import vector_indexer
from pheasant.search.vector_store import NumpyVectorStore, StubEmbedder, VectorIndexer


class GatedEmbedder(StubEmbedder):
    batch_size = 2

    def __init__(self) -> None:
        super().__init__(dim=8)
        self.release = threading.Event()
        self.entered = threading.Event()
        self.fail_next = False

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.entered.set()
        assert self.release.wait(10), "test never released the provider"
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("provider refused the batch")
        return super().embed(texts)


def _rows(prefix: str, count: int) -> list[dict[str, Any]]:
    return [
        {"id": f"{prefix}-{index}", "text": f"{prefix} text {index}", "text_hash": f"h{index}"}
        for index in range(count)
    ]


def test_a_full_queue_does_not_hold_the_caller_while_the_provider_works(tmp_path: Path) -> None:
    embedder = GatedEmbedder()
    store = NumpyVectorStore(tmp_path / "vectors")
    indexer = VectorIndexer(embedder, store, queue_size=2, background=True)

    assert indexer.index_artifact("docs", "a1", _rows("a", 2)) == 2
    assert embedder.entered.wait(5)
    assert store.count() == 0

    assert indexer.index_artifact("docs", "a2", _rows("b", 1)) == 1

    embedder.release.set()
    indexer.flush()
    assert store.count() == 3
    assert store.existing_ids(["a-0", "a-1", "b-0"]) == {"a-0", "a-1", "b-0"}


def test_flush_waits_for_the_batch_in_flight(tmp_path: Path) -> None:
    embedder = GatedEmbedder()
    store = NumpyVectorStore(tmp_path / "vectors")
    indexer = VectorIndexer(embedder, store, queue_size=2, background=True)
    indexer.index_artifact("docs", "a1", _rows("a", 2))
    assert embedder.entered.wait(5)

    done = threading.Event()

    def flush() -> None:
        indexer.flush()
        done.set()

    flusher = threading.Thread(target=flush)
    flusher.start()
    assert not done.wait(0.3), "flush returned while a batch was still in flight"
    embedder.release.set()
    flusher.join(5)
    assert done.is_set()
    assert store.count() == 2


def test_a_failed_background_batch_fails_the_next_call_and_keeps_its_work(
    tmp_path: Path,
) -> None:
    embedder = GatedEmbedder()
    embedder.fail_next = True
    embedder.release.set()
    store = NumpyVectorStore(tmp_path / "vectors")
    indexer = VectorIndexer(embedder, store, queue_size=2, background=True)

    indexer.index_artifact("docs", "a1", _rows("a", 2))
    with pytest.raises(RuntimeError, match="provider refused"):
        indexer.flush()
    assert store.count() == 0

    indexer.flush()
    assert store.count() == 2
    assert store.existing_ids(["a-0", "a-1"]) == {"a-0", "a-1"}


def test_an_error_is_raised_once_not_on_every_later_call(tmp_path: Path) -> None:
    embedder = GatedEmbedder()
    embedder.fail_next = True
    embedder.release.set()
    indexer = VectorIndexer(
        embedder, NumpyVectorStore(tmp_path / "vectors"), queue_size=2, background=True
    )
    indexer.index_artifact("docs", "a1", _rows("a", 2))
    indexer._wait_background(raise_error=False)
    indexer._error = RuntimeError("provider refused the batch")
    with pytest.raises(RuntimeError, match="provider refused"):
        indexer.index_artifact("docs", "a2", _rows("b", 1))
    assert indexer.index_artifact("docs", "a3", _rows("c", 1)) == 1
    indexer.flush()
    assert indexer.store.existing_ids(["a-0", "a-1", "c-0"]) == {"a-0", "a-1", "c-0"}


def test_reset_waits_out_a_batch_from_the_space_it_discards(tmp_path: Path) -> None:
    embedder = GatedEmbedder()
    store = NumpyVectorStore(tmp_path / "vectors")
    indexer = VectorIndexer(embedder, store, queue_size=2, background=True)
    indexer.index_artifact("docs", "a1", _rows("a", 2))
    assert embedder.entered.wait(5)

    resetter = threading.Thread(target=indexer.reset)
    resetter.start()
    resetter.join(0.3)
    assert resetter.is_alive(), "reset() did not wait for the batch in flight"
    embedder.release.set()
    resetter.join(5)
    assert store.count() == 0


def test_the_default_indexer_is_still_synchronous(tmp_path: Path) -> None:
    embedder = StubEmbedder(dim=8)
    store = NumpyVectorStore(tmp_path / "vectors")
    indexer = VectorIndexer(embedder, store, queue_size=2)
    indexer.index_artifact("docs", "a1", _rows("a", 2))
    assert store.count() == 2
    assert indexer._executor is None


def test_the_sync_engine_embeds_in_the_background_and_stores_everything(
    tmp_path: Path,
) -> None:
    from tests.conftest import make_vector_engine

    engine = make_vector_engine(tmp_path)
    assert engine.vectors.background is True
    result = engine.sync_source("notes", "full")
    assert result.status == "healthy"
    chunk_ids = {str(row["id"]) for row in engine.state.rows("SELECT id FROM chunks")}
    assert chunk_ids and engine.vectors.store.existing_ids(list(chunk_ids)) == chunk_ids
    calls = engine.vectors.embedder.calls
    engine.sync_source("notes", "incremental")
    assert engine.vectors.embedder.calls == calls


def test_remote_inflight_defaults_to_two_per_url() -> None:
    from pheasant.sync.engine import _remote_inflight_batches

    assert _remote_inflight_batches(workers=16, batches=100, urls=1, configured=0) == 2
    assert _remote_inflight_batches(workers=16, batches=100, urls=3, configured=0) == 6


def test_remote_inflight_can_see_past_a_load_balanced_url() -> None:
    from pheasant.sync.engine import _remote_inflight_batches

    assert _remote_inflight_batches(workers=16, batches=100, urls=1, configured=8) == 8
    assert _remote_inflight_batches(workers=4, batches=100, urls=1, configured=8) == 4
    assert _remote_inflight_batches(workers=16, batches=3, urls=1, configured=8) == 3
    assert _remote_inflight_batches(workers=16, batches=0, urls=1, configured=8) == 1


def _lance(tmp_path: Path) -> Any:
    pytest.importorskip("lancedb", reason="the [vector] extra is optional")
    from pheasant.search.vector_store import LanceDBVectorStore

    return LanceDBVectorStore(tmp_path / "lance")


def _write_fragments(store: Any, fragments: int, source: str = "docs") -> list[str]:
    ids: list[str] = []
    for fragment in range(fragments):
        chunk_id = f"chunk:{source}:{fragment}"
        store.upsert(
            [chunk_id],
            [[float(fragment % 7), 1.0, 0.5, 0.25]],
            [{"source_id": source, "artifact_id": f"a{fragment}"}],
        )
        ids.append(chunk_id)
    return ids


def _fragments(store: Any) -> int:
    return int(store._table().stats()["fragment_stats"]["num_fragments"])


def test_lancedb_compacts_at_the_end_of_a_sync_that_fragmented_it(tmp_path: Path) -> None:
    store = _lance(tmp_path)
    store.COMPACT_AT_SMALL_FRAGMENTS = 8
    ids = _write_fragments(store, 10)
    assert _fragments(store) == 10
    store.flush()
    assert _fragments(store) == 1
    assert store.count() == 10
    assert store.existing_ids(ids) == set(ids)
    assert store.search([3.0, 1.0, 0.5, 0.25], 1)[0][0] == "chunk:docs:3"


def test_lancedb_does_not_rewrite_the_table_for_a_small_change(tmp_path: Path) -> None:
    store = _lance(tmp_path)
    store.COMPACT_AT_SMALL_FRAGMENTS = 8
    _write_fragments(store, 3)
    store.flush()
    assert _fragments(store) == 3


def test_lancedb_flush_after_an_unchanged_sync_does_not_touch_the_table(tmp_path: Path) -> None:
    store = _lance(tmp_path)
    _write_fragments(store, 2)
    store.flush()
    opened = []
    original = store._table
    store._table = lambda: opened.append(1) or original()  # type: ignore[method-assign]
    store.flush()
    assert opened == []


def test_lancedb_source_ids_are_filtered_in_the_scan(tmp_path: Path) -> None:
    store = _lance(tmp_path)
    ours = _write_fragments(store, 3, source="it's-mine")
    _write_fragments(store, 2, source="other")
    assert store.source_chunk_ids("it's-mine") == set(ours)
    assert store.source_chunk_ids("missing") == set()


class _InterleaveOnRelease:
    def __init__(self, inner: threading.Condition, flusher: int, between: Any) -> None:
        self._inner, self._flusher, self._between, self._fired = inner, flusher, between, False

    def __enter__(self) -> Any:
        return self._inner.__enter__()

    def __exit__(self, *exc: Any) -> Any:
        result = self._inner.__exit__(*exc)
        if not self._fired and threading.get_ident() == self._flusher:
            self._fired = True
            self._between()
        return result

    def wait(self, timeout: float | None = None) -> bool:
        return self._inner.wait(timeout)

    def notify_all(self) -> None:
        self._inner.notify_all()


def flush_with_another_source_in_the_gap(indexer: VectorIndexer) -> set[str]:
    embedder = indexer.embedder
    indexer.index_artifact("a", "a-art", _rows("a", 3))

    def source_b_fills_the_queue() -> None:
        indexer.index_artifact("b", "b-art", _rows("b", 3))
        threading.Timer(0.3, embedder.release.set).start()

    indexer._state = _InterleaveOnRelease(  # type: ignore[assignment]
        indexer._state, threading.get_ident(), source_b_fills_the_queue
    )
    indexer.flush()
    ids = [f"a-{index}" for index in range(3)]
    missing = set(ids) - indexer.store.existing_ids(ids)
    embedder.release.set()
    indexer._wait_background(raise_error=False)
    return missing


def test_a_flush_waits_for_its_own_chunks_in_another_sources_batch(tmp_path: Path) -> None:
    indexer = VectorIndexer(
        GatedEmbedder(), NumpyVectorStore(tmp_path / "vectors"), queue_size=4, background=True
    )
    assert flush_with_another_source_in_the_gap(indexer) == set()


class _CountingStore(NumpyVectorStore):
    def __init__(self, directory: Path) -> None:
        super().__init__(directory)
        self.writes: list[list[str]] = []
        self.backlog: int | None = None
        self.refreshed = 0

    def upsert(self, chunk_ids: list[str], vectors: Any, payloads: Any) -> None:
        self.writes.append(list(chunk_ids))
        super().upsert(chunk_ids, vectors, payloads)

    def index_backlog(self) -> int | None:
        return self.backlog

    def flush(self) -> None:
        self.refreshed += 1
        self.backlog = 0


def _group(store: Any, **kwargs: Any) -> Any:
    from pheasant.search.vector_group_commit import GroupCommit

    clock = [0.0]
    group = GroupCommit(store, clock=lambda: clock[0], **kwargs)
    return group, clock


def _add(group: Any, ids: list[str]) -> None:
    group.add(ids, [[1.0, 0.0] for _ in ids], [{"source_id": "s"} for _ in ids])


def test_a_group_writes_once_for_many_batches(tmp_path: Path) -> None:
    store = _CountingStore(tmp_path)
    group, _clock = _group(store, max_rows=100)
    for batch in range(5):
        _add(group, [f"c{batch}-{i}" for i in range(10)])
    assert store.writes == [], "held while the window is open"
    assert group.commit() == 50
    assert len(store.writes) == 1 and len(store.writes[0]) == 50
    assert group.commit() == 0, "an empty group writes nothing"


def test_a_group_commits_when_full_or_old(tmp_path: Path) -> None:
    store = _CountingStore(tmp_path)
    group, clock = _group(store, max_rows=20, max_delay=0.25)
    _add(group, [f"a{i}" for i in range(20)])
    assert [len(w) for w in store.writes] == [20], "full"
    _add(group, ["b0"])
    clock[0] += 0.3
    _add(group, ["b1"])
    assert [len(w) for w in store.writes] == [20, 2], "its oldest row waited the window"


def test_the_last_write_of_a_chunk_wins_and_a_failed_write_keeps_the_group(tmp_path: Path) -> None:
    store = _CountingStore(tmp_path)
    group, _clock = _group(store)
    group.add(["x", "y"], [[1.0, 0.0], [0.0, 1.0]], [{"v": 1}, {"v": 1}])
    group.add(["x"], [[0.5, 0.5]], [{"v": 2}])
    failing = store.upsert
    store.upsert = lambda *_a: (_ for _ in ()).throw(RuntimeError("disk"))  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        group.commit()
    assert len(group) == 2, "nothing reached the store, nothing was lost"
    store.upsert = failing  # type: ignore[method-assign]
    group.commit()
    assert store.writes == [["y", "x"]]
    assert store.vectors_for(["x"])["x"] == pytest.approx([0.5, 0.5])


def test_an_index_backlog_makes_the_writer_wait_for_a_refresh(tmp_path: Path) -> None:
    store = _CountingStore(tmp_path)
    group, _clock = _group(store, backlog_limit=100)
    store.backlog = 50
    _add(group, ["a"])
    group.commit()
    assert store.refreshed == 0
    store.backlog = 500
    _add(group, ["b"])
    group.commit()
    assert store.refreshed == 1 and group.stats()["refreshes"] == 1


def test_the_indexer_stores_everything_in_few_writes_and_flush_is_complete(
    tmp_path: Path,
) -> None:
    store = _CountingStore(tmp_path)
    indexer = VectorIndexer(StubEmbedder(dim=8), store, queue_size=4, background=True)
    for batch in range(10):
        indexer.index_artifact("docs", f"a{batch}", _rows(f"b{batch}", 4))
    indexer.flush()
    ids = [f"b{batch}-{i}" for batch in range(10) for i in range(4)]
    assert store.existing_ids(ids) == set(ids), "flush returns with every row stored"
    assert len(store.writes) < 10, f"{len(store.writes)} writes for 10 batches"


def test_lancedb_versions_grow_by_group_not_by_batch(tmp_path: Path) -> None:
    store = _lance(tmp_path)
    indexer = VectorIndexer(StubEmbedder(dim=8), store, queue_size=4, background=True)
    indexer.index_artifact("docs", "seed", _rows("seed", 1))
    indexer.flush()
    before = store.version()
    for batch in range(12):
        indexer.index_artifact("docs", f"a{batch}", _rows(f"b{batch}", 4))
    indexer.flush()
    assert store.count() == 49
    assert store.version() - before <= 3, "one version per group, not per batch of 4"


def test_one_long_document_is_embedded_in_bounded_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vector_indexer, "MAX_ROWS", 4)
    store = NumpyVectorStore(tmp_path / "vectors")
    indexer = VectorIndexer(StubEmbedder(dim=8), store, queue_size=2, background=True)
    sizes: list[int] = []
    embed = indexer._embed_and_store
    monkeypatch.setattr(
        indexer, "_embed_and_store", lambda batch, *a: sizes.append(len(batch)) or embed(batch, *a)
    )
    done: list[int] = []
    assert indexer.index_artifact("docs", "a1", _rows("a", 21), done.append) == 21
    indexer.flush(done.append)
    assert store.count() == 21
    assert max(sizes) == 4 and sum(sizes) == 21
    assert sum(done) == 21


def test_indexing_does_not_wait_for_a_slow_embedding_provider(tmp_path: Path) -> None:
    embedder = GatedEmbedder()
    store = NumpyVectorStore(tmp_path / "vectors")
    indexer = VectorIndexer(embedder, store, queue_size=2, background=True)
    indexer.index_artifact("docs", "a1", _rows("a", 2))
    assert embedder.entered.wait(5)

    done = threading.Event()

    def index_more() -> None:
        for name in ("b", "c", "d"):
            indexer.index_artifact("docs", name, _rows(name, 4))
        done.set()

    worker = threading.Thread(target=index_more, daemon=True)
    worker.start()
    returned = done.wait(5)
    embedder.release.set()
    worker.join(5)
    assert returned, "a document waited for another document's embeddings"
    indexer.flush()
    assert store.count() == 14
