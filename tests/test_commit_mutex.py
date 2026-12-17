from concurrent.futures import ThreadPoolExecutor
from threading import Event

from pheasant.sync.commit_mutex import CommitMutex
from pheasant.telemetry.sync_trace import SyncTrace


def test_nested_commit_timed_once_and_other_source_wait_recorded() -> None:
    mutex = CommitMutex()
    blocked = Event()
    lock = mutex._lock

    class Probe:
        def acquire(self, blocking: bool = True) -> bool:
            if blocking:
                blocked.set()
            return lock.acquire(blocking=blocking)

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
