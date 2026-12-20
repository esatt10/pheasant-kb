from __future__ import annotations

import threading
import time

from pheasant.persistence.state_store import StateStore

QUERIES = [
    ("SELECT ? AS a, ? AS b, ? AS c", (1, 2, 3), {"a", "b", "c"}),
    ("SELECT ? AS x, ? AS y", (10, 20), {"x", "y"}),
    (
        "SELECT ? AS chunk_id, ? AS source_id, ? AS artifact_id",
        (1, 2, 3),
        {"chunk_id", "source_id", "artifact_id"},
    ),
    ("SELECT ? AS one", (1,), {"one"}),
]


def test_concurrent_rows_calls_never_return_a_row_with_the_wrong_shape(tmp_path) -> None:
    store = StateStore()
    store.migrate()

    errors: list[BaseException] = []
    barrier = threading.Barrier(len(QUERIES) * 6)

    def worker(sql: str, params: tuple, expected_cols: set[str]) -> None:
        barrier.wait(timeout=10)
        for _ in range(40):
            try:
                rows = store.rows(sql, params)
                for row in rows:
                    actual_cols = set(row.keys())
                    if actual_cols != expected_cols:
                        errors.append(
                            AssertionError(
                                f"row shape corrupted: expected {expected_cols}, "
                                f"got {actual_cols} for query {sql!r}"
                            )
                        )
            except BaseException as exc:  # noqa: BLE001 - capture everything, incl. IndexError
                errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(sql, params, cols))
        for sql, params, cols in QUERIES
        for _ in range(6)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert not errors, f"{len(errors)} concurrency failures, first: {errors[0]!r}"
    store.close()


def test_each_thread_gets_its_own_connection(tmp_path) -> None:
    workers = 8
    store = StateStore()
    store.migrate()

    seen: dict[int, int] = {}
    errors: list[BaseException] = []
    lock = threading.Lock()
    barrier = threading.Barrier(workers)

    def worker(index: int) -> None:
        try:
            conn_id = id(store.conn)
            barrier.wait(timeout=10)
            with lock:
                seen[index] = conn_id
        except BaseException as exc:  # noqa: BLE001 - surface, never swallow
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not errors, f"worker failed: {errors[0]!r}"
    assert len(seen) == workers
    assert len(set(seen.values())) == workers, "two threads shared one connection"
    store.close()


def test_a_slow_read_does_not_block_a_concurrent_read(tmp_path) -> None:
    store = StateStore()
    store.migrate()

    slow_started = threading.Event()
    slow_done = threading.Event()
    fast_finished_while_slow_still_running = threading.Event()

    def slow_worker() -> None:
        slow_started.set()
        store.rows("SELECT 1 FROM pg_sleep(?)", (3.0,))
        slow_done.set()

    def fast_worker() -> None:
        if not slow_started.wait(timeout=5):
            return
        time.sleep(0.2)
        store.rows("SELECT 1")
        if not slow_done.is_set():
            fast_finished_while_slow_still_running.set()

    slow = threading.Thread(target=slow_worker)
    fast = threading.Thread(target=fast_worker)
    slow.start()
    fast.start()
    slow.join(timeout=30)
    fast.join(timeout=30)

    assert slow_done.is_set(), "the slow read never completed"
    assert fast_finished_while_slow_still_running.is_set(), (
        "a fast read waited for an unrelated slow read on another thread -- "
        "reads are still serialized"
    )
    store.close()
