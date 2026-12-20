from __future__ import annotations

import threading
import time

from pheasant.search.fair_admission import FairAdmission


def _queue(admission: FairAdmission, workspace: str, granted: list[str], gate: threading.Event):
    def run() -> None:
        assert admission.acquire(timeout=10, workspace=workspace)
        granted.append(workspace)
        gate.wait(10)
        admission.release()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def _wait_for(predicate, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.005)


def test_one_workspace_is_first_come_first_served():
    admission = FairAdmission(1)
    assert admission.acquire(workspace="a")
    granted: list[str] = []
    gate = threading.Event()
    gate.set()
    threads = []
    for index in range(3):
        threads.append(_queue(admission, "a", granted, gate))
        _wait_for(lambda n=index: sum(admission.waiting().values()) == n + 1)
    admission.release()
    for thread in threads:
        thread.join(5)
    assert granted == ["a", "a", "a"]
    assert admission.acquire(timeout=0)
    admission.release()


def test_a_busy_workspace_does_not_starve_another():
    admission = FairAdmission(1)
    assert admission.acquire(workspace="busy")
    granted: list[str] = []
    gate = threading.Event()
    gate.set()
    threads = []
    for workspace in ["busy", "busy", "busy", "quiet"]:
        threads.append(_queue(admission, workspace, granted, gate))
        _wait_for(lambda w=workspace: admission.waiting().get(w, 0) >= 1)
    _wait_for(lambda: sum(admission.waiting().values()) == 4)
    admission.release()
    for thread in threads:
        thread.join(5)
    assert granted[:2] == ["busy", "quiet"]
    assert sorted(granted) == ["busy", "busy", "busy", "quiet"]


def test_a_timed_out_waiter_leaves_the_queue():
    admission = FairAdmission(1)
    assert admission.acquire(workspace="a")
    assert not admission.acquire(timeout=0.05, workspace="b")
    assert admission.waiting() == {}
    admission.release()
    assert admission.acquire(timeout=0, workspace="b")
    admission.release()
