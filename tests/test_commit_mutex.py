import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from pheasant.sync import commit_mutex
from pheasant.sync.commit_mutex import CommitMutex
from pheasant.telemetry import sync_trace
from pheasant.telemetry.sync_trace import SyncTrace


def test_nested_commit_timed_once_and_other_source_wait_recorded() -> None:
    mutex = CommitMutex()
    blocked = Event()
    lock = mutex._lock

    class Probe:
        def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
            if blocking:
                blocked.set()
            return lock.acquire(blocking, timeout)

        def release(self) -> None:
            lock.release()

    mutex._lock = Probe()
    reader = SyncTrace("live", "incremental")

    def live() -> None:
        with reader, mutex:
            pass

    with ThreadPoolExecutor(max_workers=1) as pool:
        with SyncTrace("bulk", "full") as writer, mutex:
            with mutex:
                waiting = pool.submit(live)
                assert blocked.wait(5)
            assert "mutex.held_seconds" not in writer._measures
        waiting.result(5)
    assert "mutex.held_seconds" in writer._measures
    assert "mutex.wait_other_source_seconds" in reader._measures


def test_a_waiting_sync_reports_only_while_the_holder_moves(monkeypatch) -> None:
    monkeypatch.setattr(commit_mutex, "WAIT_SECONDS", 0.02)
    monkeypatch.setattr(sync_trace, "BEAT_SECONDS", 0.0)
    mutex = CommitMutex()
    beats: list[str] = []
    holding, waiting = SyncTrace("bulk", "full"), SyncTrace("live", "incremental")
    started = Event()

    def wait() -> None:
        with waiting:
            waiting.hook(lambda phase, *_: beats.append(phase))("indexing")
            started.set()
            with mutex:
                pass

    with ThreadPoolExecutor(max_workers=1) as pool:
        with holding, mutex:
            done = pool.submit(wait)
            assert started.wait(5)
            time.sleep(0.3)
            assert beats == ["indexing"]
            for _ in range(10):
                holding.active += 1
                time.sleep(0.03)
            assert len(beats) > 2
        done.result(5)
