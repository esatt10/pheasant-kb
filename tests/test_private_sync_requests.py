from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.persistence import workspace_scope
from pheasant.sync import request_ledger
from tests.test_private_visibility import KB, region  # noqa: F401


def _elsewhere(work: Any) -> None:
    failed: list[BaseException] = []

    def run() -> None:
        try:
            work()
        except BaseException as exc:
            failed.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    assert not failed, failed


def _task() -> Any:
    return SimpleNamespace(id="idx-1", source_id=f"{KB}~notes", mode="incremental", payload={})


def _state_of(state: Any, request_id: str) -> str:
    with workspace_scope.system():
        return str(state.rows("SELECT state FROM sync_requests WHERE id=?", (request_id,))[0][0])


@pytest.mark.parametrize(
    ("settle", "expected"),
    [
        (lambda s, r: request_ledger.close(s, r, request_ledger.FINISHED), "finished"),
        (lambda s, r: request_ledger.release(s, r, dead=True), "dead"),
        (lambda s, r: request_ledger.release(s, r, dead=False), "queued"),
    ],
)
def test_a_private_sources_request_is_settled_from_any_thread(
    region: dict[str, Any],  # noqa: F811
    settle: Any,
    expected: str,
) -> None:
    state = region["state"]
    task = _task()
    _elsewhere(lambda: request_ledger.record(state, task))
    request_id = task.payload[request_ledger.PAYLOAD_KEY]
    _elsewhere(lambda: request_ledger.admit(state, task, "writer:1"))
    assert _state_of(state, request_id) == "claimed"
    _elsewhere(lambda: settle(state, request_id))
    assert _state_of(state, request_id) == expected
