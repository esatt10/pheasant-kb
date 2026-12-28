from __future__ import annotations

import multiprocessing
import time
from typing import Any

from pheasant.persistence import answer_slots
from pheasant.persistence.state_store import StateStore


def _take(start: Any, results: Any, done: Any, dsn: str) -> None:
    from pheasant.persistence.backends import PostgresBackend

    state = StateStore(backend=PostgresBackend(dsn, pool_size=2))
    start.wait(60)
    slots = [answer_slots.take(state, "deep", 2) for _ in range(2)]
    results.put(sum(slot is not None for slot in slots))
    done.wait(60)
    for slot in slots:
        if slot is not None:
            slot.release()
    state.close()


def test_two_processes_share_one_limit_of_long_answers():
    state = StateStore()
    state.migrate()
    context = multiprocessing.get_context("spawn")
    start, done, results = context.Event(), context.Event(), context.Queue()
    children = [
        context.Process(target=_take, args=(start, results, done, state.backend.dsn))
        for _ in range(2)
    ]
    for child in children:
        child.start()
    start.set()
    assert sum(results.get(timeout=90) for _ in children) == 2
    assert answer_slots.take(state, "deep", 2) is None
    done.set()
    for child in children:
        child.join(30)
    slot = answer_slots.take(state, "deep", 2)
    assert slot is not None
    slot.release()
    state.close()


def test_a_slot_whose_process_died_is_given_back():
    state = StateStore()
    state.migrate()
    held = answer_slots.take(state, "deep", 1, beat_seconds=600)
    assert held is not None
    assert answer_slots.take(state, "deep", 1) is None
    time.sleep(0.05)
    again = answer_slots.take(state, "deep", 1, stale_seconds=0.01)
    assert again is not None
    again.release()
    held.release()
    state.close()
