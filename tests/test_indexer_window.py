from __future__ import annotations

import hashlib
import json
from concurrent.futures import Future
from types import SimpleNamespace

import pytest

from pheasant.graph.working_set import RowWorkingSet
from pheasant.sync import window
from pheasant.sync.connectors import ConnectorItem
from pheasant.sync.link_recovery import manifest_digest


def test_batches_stream_and_isolate_documents():
    def items():
        for path, size in [
            ("a.txt", 2),
            ("b.txt", None),
            ("c.pdf", 2),
            ("d.txt", window.BATCH_BYTES + 1),
        ]:
            yield ConnectorItem(path, path, path, size_bytes=size)
        raise AssertionError("read beyond the requested batch")

    stream = window.batches(items(), 8)
    assert [[pos for pos, _ in next(stream)[1]] for _ in range(3)] == [[1, 2], [3], [4]]


def test_budget_releases_after_consumption_and_oversized_item_runs_alone():
    budget = window.Budget(5)
    submitted = []

    def submit(i):
        submitted.append(i)
        return i

    stream = window.ordered([(2, 1), (3, 2), (8, 3), (1, 4)], submit, 8, None, budget)
    assert next(stream) == 1 and submitted == [1, 2] and budget.used == 5
    assert next(stream) == 2 and submitted == [1, 2]
    assert next(stream) == 3 and submitted == [1, 2, 3] and budget.used == 8
    assert list(stream) == [4] and budget.used == 0


def test_cancelled_window_charges_running_work_until_done():
    budget = window.Budget(10)
    running = Future()
    running.set_running_or_notify_cancel()
    queued = Future()
    stream = window.ordered([(1, 1), (2, running), (3, queued)], lambda x: x, 3, None, budget)
    assert next(stream) == 1
    stream.close()
    assert queued.cancelled() and budget.used == 2
    running.set_result([])
    assert budget.used == 0


def test_failed_submission_releases_budget():
    budget = window.Budget(10)
    with pytest.raises(ZeroDivisionError):
        list(window.ordered([(2, 1), (2, 0)], lambda i: 1 / i, 3, None, budget))
    assert budget.used == 0


def test_manifest_digest_matches_publication():
    manifest = {"z": [1, None, True, "unicode: \u2603"] * 5000, "a": {"quote": '"'}}
    expected = json.dumps(manifest, sort_keys=True, default=str).encode()
    assert manifest_digest(manifest) == hashlib.sha256(expected).hexdigest()


def test_row_scan_merges_only_pending_changes():
    rows = SimpleNamespace(
        iter_nodes=lambda kb: iter([("a", {}), ("b", {})]),
        iter_edges=lambda kb: iter([(("a", "b"), {0: {}})]),
    )
    graph = RowWorkingSet(rows, "kb")
    graph._pending_nodes.update(["a", "c"])
    graph._nodes.update({"a": {"edited": True}, "c": {}})
    graph._pending_pairs.update([("a", "b"), ("b", "c")])
    graph._edges.update({("a", "b"): {1: {}}, ("b", "c"): {2: {}}})
    assert list(graph.iter_nodes()) == [("a", {"edited": True}), ("b", {}), ("c", {})]
    assert list(graph.iter_edges()) == [(("a", "b"), {1: {}}), (("b", "c"), {2: {}})]


def test_window_peak_does_not_track_inventory_length():
    from pheasant.sync.benchmark import run_window

    small = run_window(1000)
    large = run_window(50000)
    assert large["files"] == 50000
    assert large["peak_reserved_input_bytes"] == small["peak_reserved_input_bytes"]
    # Rebuilding even the numbered list costs multiple MiB at this size.
    assert large["peak_python_bytes"] < small["peak_python_bytes"] + 512 * 1024


def test_two_lanes_share_capacity():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    budget = window.Budget(10)
    entered = Event()

    def other():
        entered.set()
        return list(window.ordered([(8, 2)], lambda x: x, 1, None, budget))

    first = window.ordered([(8, 1)], lambda x: x, 1, None, budget)
    assert next(first) == 1
    with ThreadPoolExecutor(1) as executor:
        future = executor.submit(other)
        try:
            assert entered.wait(5)
            assert not future.done()
        finally:
            first.close()
        assert future.result(timeout=5) == [2]
    assert budget.peak == 8 and budget.used == 0
