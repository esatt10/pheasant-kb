from __future__ import annotations

from typing import Any

import pytest

from pheasant.persistence import change_events
from pheasant.persistence.change_events import Cause, caused_by
from pheasant.persistence.state_store import StateStore


def index(state: Any, name: str, sha: str, source: str = "docs") -> None:
    if not state.rows("SELECT 1 FROM sources WHERE id='docs'"):
        state.upsert_knowledge_base("kb", "kb", None, "test", "2026-12-27T00:00:00+00:00")
        state.upsert_source("docs", "kb", "docs", "document_folder", "/docs", True, {})
    state.replace_documents(
        [
            (
                {
                    "id": name,
                    "source_id": source,
                    "source_name": source,
                    "type": "text",
                    "name": name,
                    "relative_path": name,
                    "path": name,
                    "sha256": sha,
                    "last_indexed_at": "2026-12-27T00:00:00+00:00",
                },
                [],
            )
        ]
    )


@pytest.fixture
def state():
    store = StateStore()
    store.migrate()
    yield store
    store.close()


def _kinds(state: Any) -> list[str]:
    return [str(row["kind"]) for row in state.rows("SELECT kind FROM change_events ORDER BY seq")]


def test_an_event_is_written_with_its_change_or_not_at_all(state, monkeypatch):
    index(state, "one", "a")
    assert _kinds(state) == ["document.added"]

    def broken(*_args, **_kwargs):
        raise RuntimeError("the change failed")

    monkeypatch.setattr(change_events, "indexed", broken)
    with pytest.raises(RuntimeError):
        index(state, "two", "a")
    assert state.rows("SELECT id FROM artifacts WHERE id='two'") == []
    assert _kinds(state) == ["document.added"]


def test_an_event_carries_what_caused_it_and_each_reader_acknowledges_its_own(state):
    with caused_by(Cause("root", 1, agent="helper", person="ana")):
        index(state, "one", "a")
    event = change_events.waiting(state, "r1")[0]
    assert event["cause"]["agent"] == "helper" and event["cause"]["person"] == "ana"
    change_events.acknowledge(state, "r1", [event["id"]])
    assert change_events.waiting(state, "r1") == []
    assert [e["id"] for e in change_events.waiting(state, "r2")] == [event["id"]]
