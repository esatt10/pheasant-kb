from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from pheasant.services import builder_concepts, fluid


class State:
    def __init__(self):
        self.backend = SimpleNamespace(conn=nullcontext(object()))
        self.queries = []

    def rows(self, sql, params=()):
        self.queries.append((sql, params))
        if "to_regclass" in sql:
            return [{"name": "idx_chunks_fts_vector"}]
        return [
            {
                "id": "one",
                "source_id": "src",
                "relative_path": "report.md",
                "sha256": "digest",
                "text": "quartz in text",
                "score": 0.5,
            }
        ]


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(builder_concepts.storage, "lock", lambda conn: None)
    obj = object.__new__(fluid.Fluid)
    obj.state = State()
    obj.authorize_kb = lambda actor, kb: kb == "kb"
    obj.documents = lambda actor, kb: [
        {"id": "one", "source": "src", "path": "report.md", "sha256": "digest"},
        {"id": "two", "source": "src", "path": "report-hidden.md", "sha256": "other"},
    ]
    return obj


def test_exact_scope_and_depth(service):
    files = [{"origin": "kb", "id": "one", "source": "src", "path": "report.md"}]
    shallow = builder_concepts.search(service, "alice", "report", "shallow", ["kb"], files)
    assert [row["id"] for row in shallow["results"]] == ["one"]
    assert builder_concepts.search(service, "alice", "report", "shallow", ["kb"], files, 50)[
        "results"
    ]
    assert service.state.queries == []
    deep = builder_concepts.search(service, "alice", "quartz", "deep", ["kb"], files)
    assert deep["results"][0]["snippet"] == "quartz in text"
    assert service.state.queries[-1][1][0] == ["one"]
    assert (
        builder_concepts.search(service, "alice", "quartz", "shallow", ["kb"], files)["results"]
        == []
    )
    with pytest.raises(ValueError, match="unavailable"):
        builder_concepts.search(
            service, "alice", "report", "shallow", ["kb"], [dict(files[0], path="missing")]
        )
    with pytest.raises(ValueError):
        builder_concepts.search(service, "alice", "report", "shallow", [], files)


def test_revocation_during_search(service):
    calls = 0
    original = service.documents

    def changing(actor, kb):
        nonlocal calls
        calls += 1
        return original(actor, kb) if calls == 1 else []

    service.documents = changing
    with pytest.raises(ValueError, match="changed"):
        builder_concepts.search(service, "alice", "report", "shallow", ["kb"], [])
