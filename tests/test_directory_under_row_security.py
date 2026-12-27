from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from pheasant.persistence import fleet_store, usage_ledger, workspace_scope
from pheasant.persistence.backends import PostgresBackend
from pheasant.persistence.graph_rows import GraphRowStore
from pheasant.persistence.graph_store import GraphStore
from pheasant.persistence.snapshot_stream import write_snapshot
from pheasant.persistence.state_store import StateStore
from pheasant.telemetry.usage import METER, channel

DIRECTORY = "PHEASANT_TEST_DIRECTORY_URL"


@pytest.fixture()
def region(fresh_database: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[StateStore]:
    workspace_scope.configure("region", enforced=True)
    store = StateStore(backend=PostgresBackend(fresh_database(), pool_size=2))
    store.migrate()
    store.upsert_knowledge_base("region", "region", None, "test", "2026-12-21T00:00:00Z")
    monkeypatch.setenv(DIRECTORY, fresh_database())
    fleet_store.close_all()
    workspace_scope.serve_requests()
    try:
        yield store
    finally:
        METER.unbind()
        fleet_store.close_all()
        workspace_scope.configure("", enforced=False)
        store.close()


def _config() -> Any:
    return SimpleNamespace(
        knowledge_base_id="region",
        fleet=SimpleNamespace(enabled=True, slot="kb-01", dsn_env=DIRECTORY),
        storage=SimpleNamespace(manage_schema=True),
    )


def test_the_directory_is_opened_and_protected_by_its_owner_inside_a_request(region) -> None:
    with workspace_scope.bind("region"), workspace_scope.as_principal("dana@example.com"):
        store = fleet_store.open_store(_config())
        assert store.rows("SELECT current_user = session_user AS owner")[0]["owner"]
        with METER._lock:
            METER._target = (region, "region")
            METER._mirror_source = _config()
            METER._flushed_at = time.monotonic()
        with channel("api"):
            METER.count("ask", 3)
        assert METER.flush() == 1
    kept = "SELECT requests FROM usage_daily WHERE kind = 'ask'"
    assert [row["requests"] for row in store.rows(kept)] == [3]
    with workspace_scope.pool(), workspace_scope.system():
        assert [row["requests"] for row in region.rows(kept)] == [3]
    with pytest.raises(Exception, match="append-only"):
        store.execute("DELETE FROM usage_daily")


def test_a_directory_that_cannot_be_opened_is_not_retried_at_once_and_leaks_no_pool(
    region, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[Any] = []

    def refuse(store: Any) -> None:
        attempts.append(store)
        raise RuntimeError("permission denied for schema public")

    monkeypatch.setattr(usage_ledger, "protect", refuse)
    for _ in range(3):
        with pytest.raises(RuntimeError, match="permission denied"):
            fleet_store.open_store(_config())
    assert len(attempts) == 1
    assert attempts[0].backend._pool._closed

    monkeypatch.undo()
    monkeypatch.setenv(DIRECTORY, attempts[0].backend.dsn)
    monkeypatch.setattr(fleet_store, "OPEN_RETRY_SECONDS", 0.0)
    fleet_store._FAILED.clear()
    assert fleet_store.open_store(_config()) is not None


def test_history_is_streamed_from_one_snapshot_under_row_security(region, tmp_path) -> None:
    rows = GraphRowStore(region)
    with workspace_scope.pool(), workspace_scope.system():
        rows.apply_delta(
            "region",
            node_upserts=[("n1", {"id": "n1"}), ("n2", {"id": "n2"})],
            edge_upserts=[("n1", "n2", 0, {"type": "references"})],
        )
        rows.publish("region")
        store = GraphStore(tmp_path, region, "rows")
        path = write_snapshot(store, "region", "2026-12-21T04:00:00Z", threading.Event())
        assert set(store.read_snapshot(path).nodes) == {"n1", "n2"}
        with region.conn:
            region.backend.begin_snapshot()
            assert (
                region.rows("SELECT current_setting('transaction_isolation') AS level")[0]["level"]
                == "repeatable read"
            )
        assert (
            region.rows("SELECT current_setting('transaction_isolation') AS level")[0]["level"]
            == "read committed"
        )
