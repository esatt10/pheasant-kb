from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pheasant.sync import failures, writer
from tests.conftest import make_vector_engine, run_sync


@pytest.fixture
def state_store(tmp_path: Path) -> Any:
    return make_vector_engine(tmp_path).state


def _source(url: str = "https://github.com/o/r") -> Any:
    repo = SimpleNamespace(clone_url=url, clone_ref="")
    return SimpleNamespace(name="repo", path="/x", repo=repo, urls=[], connector=None)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        ("git: could not read Username for 'https://github.com'", failures.NOT_FOUND),
        ("Permission denied (publickey)", failures.SIGN_IN),
        ("ssh: Could not resolve hostname github.com", failures.NETWORK),
        ("source path does not exist: /x", failures.MISSING),
        ("division by zero", failures.OTHER),
    ],
)
def test_an_error_is_read_as_one_reason(error: str, reason: str) -> None:
    assert failures.reason_of(error) == reason


def test_three_identical_failures_pause_and_a_new_address_starts_over(state_store: Any) -> None:
    counts = [
        failures.note(state_store, _source(), "repo", f"repository not found after {n} ms")
        for n in (3, 17, 250)
    ]
    assert [record["paused"] for record in counts] == [False, False, True]
    assert failures.not_paused([_source()], state_store) == []
    moved = _source("https://github.com/o/new")
    assert failures.not_paused([moved], state_store) == [moved]
    assert failures.note(state_store, moved, "repo", "repository not found")["count"] == 1
    failures.clear(state_store, "repo")
    assert failures.records(state_store) == {}


def test_a_short_outage_counts_once(state_store: Any) -> None:
    for _ in range(5):
        record = failures.note(state_store, _source(), "repo", "connection timed out")
    assert record["count"] == 1 and not record["paused"]


def test_a_failure_before_writing_is_clean_and_one_after_is_not(tmp_path: Any) -> None:
    engine = make_vector_engine(tmp_path)
    with failures.staged() as stage:
        run_sync(engine, source_name="notes", mode="full")
    assert stage == {"known": True, "wrote": True}
    with failures.staged() as stage, pytest.raises(ValueError, match="Unsupported sync mode"):
        engine.sync_source("notes", "nonsense")
    assert stage["wrote"] is False


class _Child:
    made: list[_Child] = []
    hold = threading.Event()

    def __init__(self, path: str, slots: int, owner: Any, pending: dict, cond: Any) -> None:
        self.token = str(len(_Child.made))
        self.slots, self.owner, self.pending = slots, owner, pending
        self.stamp = Path(path).read_bytes()
        self.active = 0
        self.alive = True
        self.errors: list[str] = []
        self.ops: list[str] = []
        self.ran: list[str] = []
        _Child.made.append(self)

    def send(self, message: dict) -> None:
        if message.get("op"):
            self.ops.append(message["op"])
            return
        rid, source = message["rid"], message["source"]
        self.ran.append(source)

        def answer() -> None:
            if source == "slow":
                _Child.hold.wait(10)
            report: dict[str, Any] = {"status": "ok", "results": []}
            if source.startswith("bad"):
                report = {"status": "failed", "error": "x", "results": []}
                if source == "bad-reading":
                    report["clean"] = True
            self.pending[rid][1].put({"marker": "pheasant.writer.result", "report": report})

        threading.Thread(target=answer, daemon=True).start()

    def stop(self) -> None:
        self.alive = False

    def end(self) -> None:
        self.alive = False


@pytest.fixture
def session(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    path = tmp_path / "pheasant.yaml"
    path.write_text("a", encoding="utf-8")
    _Child.made, _Child.hold = [], threading.Event()
    monkeypatch.setattr(writer, "_Child", _Child)
    yield writer.Session(str(path), 4)
    _Child.hold.set()


def _run(session: Any, source: str) -> dict:
    return session.run({"source": source}, 10, None)


def test_a_failure_while_reading_leaves_the_writer_running(session: Any) -> None:
    assert _run(session, "bad-reading")["status"] == "failed"
    assert _run(session, "good")["status"] == "ok"
    assert len(_Child.made) == 1 and _Child.made[0].alive


def test_a_failure_while_writing_hands_over_without_waiting_for_others(session: Any) -> None:
    slow = threading.Thread(target=_run, args=(session, "slow"))
    slow.start()
    while not _Child.made or "slow" not in _Child.made[0].ran:
        time.sleep(0.01)
    assert _run(session, "bad-writing")["status"] == "failed"
    assert _run(session, "good")["status"] == "ok"
    assert slow.is_alive(), "the unrelated load was waited for"
    first, second = _Child.made
    assert first.ops == ["retire"] and first.alive
    assert second.ran == ["good"]
    _Child.hold.set()
    slow.join(10)
    assert session.finishing is None and session.current is second


def test_only_two_writers_ever_run_at_once(session: Any) -> None:
    slow = threading.Thread(target=_run, args=(session, "slow"))
    slow.start()
    while not _Child.made or "slow" not in _Child.made[0].ran:
        time.sleep(0.01)
    for _ in range(3):
        _run(session, "bad-writing")
    assert sum(1 for child in _Child.made if child.active) <= 2
    _Child.hold.set()
    slow.join(10)
    assert _run(session, "good")["status"] == "ok"


def test_only_idle_link_writer_expires(session, monkeypatch):
    monkeypatch.setattr(threading.Timer, "start", lambda self: None)
    assert _run(session, "normal")["status"] == "ok"
    assert session.expiry is None
    session.independent_links = True
    assert _run(session, "links")["status"] == "ok"
    stale = session.expiry
    child = session.current
    assert _run(session, "links")["status"] == "ok"
    stale.function()
    assert child.alive and session.current is child
    session.expiry.function()
    assert not child.alive and session.current is None
    assert _run(session, "links")["status"] == "ok"
    assert session.current is not child
    session.stop()
