"""Independent PostgreSQL sessions must never optimize one table together."""

from threading import Event
from types import SimpleNamespace

import pytest

from pheasant.persistence.state_store import StateStore
from pheasant.search import vector_ann
from pheasant.search.vector_maintenance import Maintenance


def test_partition_maintenance_exclusion_and_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    entered, release, other = Event(), Event(), Event()
    states = [StateStore(), StateStore()]
    monkeypatch.setattr(vector_ann, "reconcile", lambda *_: "current")

    def hold(table: str) -> None:
        entered.set()
        assert release.wait(10)

    def actor(state: StateStore, compact: object) -> Maintenance:
        return Maintenance(
            state,
            SimpleNamespace(
                location="az://test/shared",
                TABLE="chunks",
                settings=None,
                _database=lambda: SimpleNamespace(open_table=lambda name: name),
                _compact=compact,
            ),
        )

    first = actor(states[0], hold)
    second = actor(states[1], lambda _: other.set())
    try:
        active = first.request()
        assert entered.wait(5)
        queued = first.request()
        assert first.request() is queued
        waiting = second.request()
        assert not other.wait(0.3)
        release.set()
        assert active.result(10) and waiting.result(10) and queued.result(10)
        assert other.is_set()
        first.store._compact = lambda _: 1 / 0
        assert not first.request().result(5)
        assert second.request().result(5)
    finally:
        release.set()
        for owner in (first, second):
            owner._pool.shutdown()
        for state in states:
            state.close()
