from __future__ import annotations

import concurrent.futures
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pheasant.search.vector_group_commit import MAX_ROWS, GroupCommit

if TYPE_CHECKING:
    from pheasant.search.vector_store import Embedder, VectorStore

WAITING_ROWS = 100_000


class VectorIndexer:
    def __init__(
        self,
        embedder: Embedder,
        store: VectorStore,
        queue_size: int | None = None,
        max_parallel_embeddings: int = 1,
        *,
        background: bool = False,
        donors: Callable[[list[str]], dict[str, list[str]]] | None = None,
    ):
        self.embedder = embedder
        self.donors = donors
        self._reused: dict[str, int] = {}
        self._apart: set[str] = set()
        self._offers: dict[str, Callable[[str], list[float] | None]] = {}
        self._held: set[str] = set()
        self.store = store
        self.max_parallel_embeddings = max(1, int(max_parallel_embeddings or 1))
        configure_parallelism = getattr(embedder, "configure_parallelism", None)
        if callable(configure_parallelism):
            configure_parallelism(self.max_parallel_embeddings)
        provider_batch_size = int(getattr(embedder, "batch_size", 64) or 64)
        self.queue_size = int(queue_size or provider_batch_size * self.max_parallel_embeddings)
        self.background = bool(background)
        self._pending: list[dict[str, Any]] = []
        self._state = threading.Condition()
        self._store_lock = threading.RLock()
        self._inflight = 0
        self._seq = 0
        self._outstanding: dict[int, str] = {}
        self._error: BaseException | None = None
        self._executor: concurrent.futures.ThreadPoolExecutor | None = None
        self._group = self._new_group()

    def _new_group(self) -> GroupCommit:
        return GroupCommit(self.store, max_rows=MAX_ROWS if self.background else 1)

    def index_artifact(
        self,
        source_id: str,
        artifact_id: str,
        chunk_rows: list[dict[str, Any]],
        on_progress: Callable[[int], None] | None = None,
        *,
        later: bool = False,
    ) -> int:
        self._raise_background_error()
        if source_id in self._apart:
            return 0
        ids = [str(chunk["id"]) for chunk in chunk_rows]
        with self._store_lock:
            existing = self.store.existing_ids(ids)
        pending = [chunk for chunk in chunk_rows if str(chunk["id"]) not in existing]
        if pending and self.donors is not None:
            pending = self._reuse(source_id, artifact_id, pending)
        if pending and source_id in self._offers:
            pending = self._take_offered(source_id, artifact_id, pending)
        if not pending or source_id in self._held:
            return 0
        if later:
            return len(pending)
        with self._state:
            for chunk in pending:
                self._seq += 1
                self._outstanding[self._seq] = source_id
                self._pending.append(
                    {
                        "seq": self._seq,
                        "id": str(chunk["id"]),
                        "text": str(chunk["text"]),
                        "source_id": source_id,
                        "artifact_id": artifact_id,
                        "text_hash": chunk.get("text_hash"),
                    }
                )
            full = len(self._pending) >= self.queue_size
        if full:
            if self.background:
                self._submit_background(on_progress)
            else:
                self.flush_pending(on_progress=on_progress, store=False)
        return len(pending)

    def offer(self, source_id: str, vectors: Callable[[str], list[float] | None]) -> None:
        self._offers[source_id] = vectors

    def hold(self, source_id: str, apart: bool = False) -> None:
        self._held.add(source_id)
        (self._apart.add if apart else self._apart.discard)(source_id)
        self._offers.pop(source_id, None)

    def release(self, source_id: str) -> None:
        self._held.discard(source_id)

    def withdraw(self, source_id: str) -> None:
        self._offers.pop(source_id, None)

    def _take_offered(
        self, source_id: str, artifact_id: str, pending: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        offered = self._offers[source_id]
        found = [(chunk, offered(str(chunk.get("text_hash") or ""))) for chunk in pending]
        self._store_known(source_id, artifact_id, [(c, v) for c, v in found if v is not None])
        return [chunk for chunk, vector in found if vector is None]

    def _reuse(
        self, source_id: str, artifact_id: str, pending: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        from pheasant.search.embedding_reuse import record_reused, reusable_vectors

        with self._store_lock:
            reused = reusable_vectors(self.store, self.donors, pending)
            if not reused:
                return pending
            hits = [chunk for chunk in pending if str(chunk["id"]) in reused]
            self._store_known(source_id, artifact_id, [(c, reused[str(c["id"])]) for c in hits])
        record_reused(len(hits))
        return [chunk for chunk in pending if str(chunk["id"]) not in reused]

    def _store_known(
        self, source_id: str, artifact_id: str, known: list[tuple[dict[str, Any], list[float]]]
    ) -> None:
        if not known:
            return
        with self._store_lock:
            self._group.add(
                [str(chunk["id"]) for chunk, _ in known],
                [vector for _, vector in known],
                [
                    {
                        "source_id": source_id,
                        "artifact_id": artifact_id,
                        "text_hash": chunk.get("text_hash"),
                    }
                    for chunk, _ in known
                ],
            )
        with self._state:
            self._reused[source_id] = self._reused.get(source_id, 0) + len(known)

    def take_reused(self, source_id: str) -> int:
        with self._state:
            return self._reused.pop(source_id, 0)

    def flush_pending(
        self,
        on_progress: Callable[[int], None] | None = None,
        *,
        store: bool = True,
        source_id: str | None = None,
    ) -> None:
        with self._state:
            mine = {
                seq
                for seq, owner in self._outstanding.items()
                if source_id is None or owner == source_id
            }
        while True:
            with self._state:
                batch: list[dict[str, Any]] | None = None
                while batch is None:
                    if self._error is not None:
                        error, self._error = self._error, None
                        raise error
                    if mine.isdisjoint(self._outstanding):
                        break
                    if any(source_id in (None, item["source_id"]) for item in self._pending):
                        batch = self._take_batch(source_id)
                        break
                    self._state.wait()
            if batch is None:
                if store:
                    with self._store_lock:
                        self._group.commit()
                return
            try:
                self._embed_and_store(batch, on_progress)
            except BaseException:
                with self._state:
                    self._pending = batch + self._pending
                raise

    def _embed_and_store(
        self,
        batch: list[dict[str, Any]],
        on_progress: Callable[[int], None] | None,
        surface: str | None = None,
    ) -> None:
        grouped = self._embed(batch, on_progress, surface)
        vectors = [vector for _, group in grouped for vector in group]
        with self._store_lock:
            self._add(batch, vectors)
            if len(batch) <= 32 and self._inflight <= 1 and not self._pending:
                self._group.commit()
        with self._state:
            for item in batch:
                self._outstanding.pop(item["seq"], None)
            self._state.notify_all()

    def stored(self, chunk_ids: list[str]) -> set[str]:
        with self._store_lock:
            return self.store.existing_ids(chunk_ids) | self._group.held(chunk_ids)

    def embed_owed(
        self, items: list[dict[str, Any]], alive: Callable[[list[str]], set[str]]
    ) -> int:
        held = self.stored([str(item["id"]) for item in items])
        batch = [item for item in items if str(item["id"]) not in held]
        kept: list[tuple[list[dict[str, Any]], list[list[float]]]] = []
        try:
            self._embed(batch, None, "indexing", kept)
        finally:
            done = [pair for group, vectors in kept for pair in zip(group, vectors, strict=True)]
            if done:
                with self._store_lock:
                    living = alive([str(item["id"]) for item, _ in done])
                    done = [pair for pair in done if str(pair[0]["id"]) in living]
                    self._add([item for item, _ in done], [vector for _, vector in done])
                    self._group.commit()
        return len(done)

    def _add(self, batch: list[dict[str, Any]], vectors: list[list[float]]) -> None:
        self._group.add(
            [str(item["id"]) for item in batch],
            vectors,
            [
                {
                    "source_id": item["source_id"],
                    "artifact_id": item["artifact_id"],
                    "text_hash": item["text_hash"],
                }
                for item in batch
            ],
        )

    def _embed(
        self,
        batch: list[dict[str, Any]],
        on_progress: Callable[[int], None] | None,
        surface: str | None = None,
        kept: list[tuple[list[dict[str, Any]], list[list[float]]]] | None = None,
    ) -> list[tuple[list[dict[str, Any]], list[list[float]]]]:
        from pheasant import cancel_scope
        from pheasant.telemetry import usage as metering

        surface = surface or metering.current_channel() or "indexing"
        batch_size = max(1, int(getattr(self.embedder, "batch_size", len(batch)) or len(batch)))
        groups = [batch[start : start + batch_size] for start in range(0, len(batch), batch_size)]
        grouped: dict[int, list[list[float]]] = {}
        kept = [] if kept is None else kept

        def embed_group(group: list[dict[str, Any]]) -> list[list[float]]:
            with metering.channel(surface):
                return self.embedder.embed([str(item["text"]) for item in group])

        embed_group = cancel_scope.propagate(embed_group)
        failed: BaseException | None = None

        if self.max_parallel_embeddings <= 1 or len(groups) <= 1:
            for index, group in enumerate(groups):
                grouped[index] = embed_group(group)
                kept.append((group, grouped[index]))
                if on_progress is not None:
                    on_progress(len(group))
        else:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(self.max_parallel_embeddings, len(groups)),
                thread_name_prefix="pheasant-embed",
            ) as executor:
                futures = {
                    executor.submit(embed_group, group): (index, len(group))
                    for index, group in enumerate(groups)
                }
                for future in concurrent.futures.as_completed(futures):
                    index, size = futures[future]
                    try:
                        grouped[index] = future.result()
                    except BaseException as exc:  # noqa: BLE001 - raised once the rest land
                        failed = failed or exc
                        for waiting in futures:
                            waiting.cancel()
                        continue
                    kept.append((groups[index], grouped[index]))
                    if on_progress is not None:
                        on_progress(size)

        if failed is not None:
            raise failed
        return [(groups[index], grouped[index]) for index in sorted(grouped)]

    def _take_batch(self, source_id: str | None = None) -> list[dict[str, Any]]:
        size = max(self.queue_size, MAX_ROWS)
        if source_id is not None:
            self._pending.sort(key=lambda item: item["source_id"] != source_id)
        batch, self._pending = self._pending[:size], self._pending[size:]
        return batch

    def _submit_background(self, on_progress: Callable[[int], None] | None) -> None:
        with self._state:
            while self._inflight and self._error is None and len(self._pending) > WAITING_ROWS:
                self._state.wait()
            if self._inflight or self._error is not None or not self._pending:
                return
            batch = self._take_batch()
            self._inflight += 1
            if self._executor is None:
                self._executor = concurrent.futures.ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="pheasant-embed-bg"
                )
            executor = self._executor
        from pheasant.telemetry import usage as metering

        executor.submit(
            self._run_background, batch, on_progress, metering.current_channel() or "indexing"
        )

    def _run_background(
        self,
        batch: list[dict[str, Any]],
        on_progress: Callable[[int], None] | None,
        surface: str = "indexing",
    ) -> None:
        try:
            while batch:
                self._embed_and_store(batch, on_progress, surface)
                with self._state:
                    more = len(self._pending) >= self.queue_size and self._error is None
                    batch = self._take_batch() if more else []
        except BaseException as exc:  # noqa: BLE001 - re-raised on the caller's thread
            with self._state:
                self._pending = batch + self._pending
                if self._error is None:
                    self._error = exc
        finally:
            with self._state:
                self._inflight -= 1
                self._state.notify_all()

    def _wait_background(self, *, raise_error: bool = True) -> None:
        with self._state:
            while self._inflight:
                self._state.wait()
            error, self._error = self._error, None
        if error is not None and raise_error:
            raise error

    def _raise_background_error(self) -> None:
        with self._state:
            error, self._error = self._error, None
        if error is not None:
            raise error

    def prune_source(self, source_id: str, live_chunk_ids: set[str]) -> int:
        with self._store_lock:
            self._group.commit()
            stale = sorted(self.store.source_chunk_ids(source_id) - set(live_chunk_ids))
            if not stale:
                return 0
            return self.store.delete(chunk_ids=stale)

    def drop(self, chunk_ids: list[str]) -> int:
        with self._store_lock:
            self._group.commit()
            return self.store.delete(chunk_ids=chunk_ids)

    def close(self) -> None:
        self._wait_background(raise_error=False)
        if self._executor is not None:
            self._executor.shutdown()
        with self._store_lock:
            self._group.commit()
        keeper = getattr(self.store, "maintenance", None)
        if keeper is not None:
            keeper.close()

    def reset(self) -> int:
        with self._state:
            self._pending = []
        self._wait_background(raise_error=False)
        with self._state:
            self._pending = []
            self._outstanding.clear()
        with self._store_lock:
            self._group = self._new_group()
            return self.store.reset()

    def flush(
        self, on_progress: Callable[[int], None] | None = None, *, source_id: str | None = None
    ) -> None:
        self.flush_pending(on_progress=on_progress, source_id=source_id)
        with self._store_lock:
            self.store.flush()
