from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence.backends import PostgresBackend
from pheasant.services import graph_views, index_queue

POLLED = [
    "/sources",
    "/overview",
    "/ingest/monitor",
    "/documents/tree",
    "/activity",
    "/live-sources",
    "/region/status",
    "/watches",
    "/connections",
    "/gaps",
    "/models",
]


@contextmanager
def _counted(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, int]]:
    seen = {"statements": 0, "rows": 0}
    run = PostgresBackend._run

    def counted(self, conn, sql, params):
        found = run(self, conn, sql, params)
        seen["statements"] += 1
        seen["rows"] += len(found)
        return found

    with monkeypatch.context() as patch:
        patch.setattr(PostgresBackend, "_run", counted)
        yield seen


def _client(root: Path, sources: int) -> TestClient:
    entries = []
    for n in range(sources):
        folder = root / "ws" / f"s{n:02d}"
        folder.mkdir(parents=True)
        for f in range(3):
            (folder / f"d{f}.md").write_bytes(f"# D {f}\n\nText {n} {f}.\n".encode())
        entries.append(
            {
                "name": f"s{n:02d}",
                "type": "document_folder",
                "path": str(folder),
                "include": ["**/*.md"],
            }
        )
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "polls",
                "defaults": "standalone",
                "state_path": str(root / "state"),
                "workspace_root": str(root / "ws"),
                "exports_path": str(root / "exports"),
            },
            "storage": {"graph_snapshots": False, "row_security": True},
            "sources": entries,
        }
    )
    config.artifacts.index_on_save = False
    config.sync.scheduler.enabled = False
    for source in config.sources:
        source.sync.on_startup = False
    tools = PheasantTools(config)
    for source in config.sources:
        tools.engine.sync_source(source.name, "full")
    tools.engine.close()
    return TestClient(create_app(config, config_path=str(root / "p.yaml")))


def test_what_the_ui_polls_does_not_cost_statements_per_source(
    tmp_path, monkeypatch, fresh_database
) -> None:
    cost: dict[int, dict[str, int]] = {}
    for sources in (2, 8):
        monkeypatch.setenv("PHEASANT_DATABASE_URL", fresh_database())
        with _client(tmp_path / str(sources), sources) as client:
            cost[sources] = {}
            for path in POLLED:
                assert client.get(path).status_code == 200, path
                fewest = 10_000
                for _ in range(3):
                    with _counted(monkeypatch) as seen:
                        client.get(path)
                    fewest = min(fewest, seen["statements"])
                cost[sources][path] = fewest
    grown = {
        path: (cost[2][path], cost[8][path])
        for path in POLLED
        if cost[8][path] - cost[2][path] > (8 if path == "/ingest/monitor" else 3)
    }
    assert not grown, grown
    assert max(cost[8].values()) < 40, cost[8]


def test_a_poll_that_lists_the_queue_does_not_connect_to_the_broker(monkeypatch) -> None:
    asked = []
    queue = SimpleNamespace(
        listing="ledger",
        outstanding=lambda limit: [],
        depth=lambda: asked.append(1) or {},
        close=lambda: None,
    )
    monkeypatch.setattr(index_queue, "queue_from_config", lambda config, state: queue)
    context = SimpleNamespace(
        knowledge_base=lambda kb: "kb", config=SimpleNamespace(sync=None), state=None
    )
    index_queue.queue_status(context, None, with_depth=False)
    assert asked == []
    index_queue.queue_status(context, None)
    assert asked == [1]
    queue.outstanding = lambda limit: None
    index_queue.queue_status(context, None, with_depth=False)
    assert asked == [1, 1]


def test_slow_graph_diagnostics_run_once_and_serve_while_the_graph_moves(monkeypatch) -> None:
    ran = []

    def slow(graph, scope, top, generation):
        ran.append(generation)
        time.sleep(0.2)
        return {"generation": generation}

    monkeypatch.setattr(graph_views, "SLOW_SECONDS", 0.1)
    monkeypatch.setattr(graph_views, "_diagnose", slow)
    graph = SimpleNamespace(kb_id="kb")
    scope = graph_views.GraphScope()
    answers: list[dict] = []
    threads = [
        threading.Thread(
            target=lambda: answers.append(graph_views.diagnostics(graph, scope, 5, "g1"))
        )
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert ran == ["g1"]
    assert answers == [{"generation": "g1"}] * 4
    assert graph_views.diagnostics(graph, scope, 5, "g2") == {"generation": "g1"}
    monkeypatch.setattr(graph_views, "SERVE_STALE_SECONDS", 0.0)
    assert graph_views.diagnostics(graph, scope, 5, "g2") == {"generation": "g2"}
    assert graph_views.diagnostics(graph, graph_views.GraphScope(exclude=frozenset("x")), 5, "g2")
    assert ran == ["g1", "g2", "g2"]


def test_kept_graph_diagnostics_are_never_shared_between_people(monkeypatch) -> None:
    from pheasant.persistence import workspace_scope

    monkeypatch.setattr(graph_views, "SLOW_SECONDS", 0.0)
    monkeypatch.setattr(
        graph_views,
        "_diagnose",
        lambda graph, scope, top, generation: {
            "reader": workspace_scope.request_principal(),
            "workspace": workspace_scope.current(),
        },
    )
    graph = SimpleNamespace(kb_id="kb")
    scope = graph_views.GraphScope()
    for generation in ("g1", "g2"):
        for person in ("dana@example.com", "eve@example.com"):
            for workspace in ("one", "two"):
                with workspace_scope.as_principal(person), workspace_scope.bind(workspace):
                    found = graph_views.diagnostics(graph, scope, 5, generation)
                assert found == {"reader": person, "workspace": workspace}
