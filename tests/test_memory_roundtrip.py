from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from pheasant.artifacts.formation import admit, run_candidate_rules, run_session_digests
from pheasant.artifacts.store import MemoryStore, memory_source
from pheasant.config.schema import PheasantConfig
from pheasant.sync import log_queue as lq
from pheasant.sync.queue import drain

pytestmark = pytest.mark.module_database

TIMINGS: dict[str, float] = {}


class _Phase:
    def __init__(self, name: str) -> None:
        self.name = name

    def __enter__(self) -> _Phase:
        self._started = time.perf_counter()
        return self

    def __exit__(self, *_exc: Any) -> None:
        TIMINGS[self.name] = round((time.perf_counter() - self._started) * 1000.0, 1)


@pytest.fixture(scope="module")
def region(tmp_path_factory: Any) -> Any:
    root = tmp_path_factory.mktemp("roundtrip")
    docs = root / "ws" / "docs" / "deploy"
    docs.mkdir(parents=True)
    (docs / "rollout.md").write_text(
        "# Rollout\n\nThe pheasant-flock service coordinates every rollout and canary.\n",
        encoding="utf-8",
    )
    (docs / "canary.md").write_text(
        "# Canary\n\nCanary steps are driven by the pheasant-flock service before promotion.\n",
        encoding="utf-8",
    )
    for name in ("state", "exports", "memory"):
        (root / name).mkdir(parents=True, exist_ok=True)

    from tests.conftest import make_nats_queue_settings

    _index_queue = make_nats_queue_settings()
    raw = {
        "pheasant": {
            "name": "roundtrip",
            "state_path": str(root / "state"),
            "workspace_root": str(root / "ws"),
            "exports_path": str(root / "exports"),
        },
        "storage": {"graph_snapshots": False},
        "observability": {
            "interactions": {
                "enabled": True,
                "flush_batch_size": 1,
                "hot_retention_days": 0,
                "cold_enabled": True,
                "queue": {
                    "enabled": True,
                    "backend": "nats",
                    "nats_stream": f"TEST_LOGS_{_index_queue['nats_stream'][-10:]}",
                    "nats_subject": f"test.{_index_queue['nats_stream'][-10:]}.logs",
                    "nats_durable": f"test-loggers-{_index_queue['nats_stream'][-10:]}",
                },
            }
        },
        "sync": {"queue": dict(_index_queue, enabled=False)},
        "memory": {"formation": {"enabled": True, "min_observations": 2, "min_sessions": 2}},
        "sources": [
            {
                "name": "docs",
                "type": "markdown_folder",
                "path": str(docs),
                "include": ["**/*.md"],
                "sync": {"on_startup": False},
            },
            {
                "name": "agent-memory",
                "type": "memory",
                "path": str(root / "memory"),
                "sync": {"on_startup": False},
            },
        ],
    }
    config_path = root / "pheasant.yaml"
    config_path.write_text(yaml.safe_dump(raw), encoding="utf-8")

    from pheasant.api.app import create_app

    app = create_app(PheasantConfig.model_validate(raw), config_path=str(config_path))
    app.state.engine.sync_source("docs", "full")
    return {"app": app, "root": root, "config": app.state.config}


def test_the_whole_loop_from_a_search_to_a_memory_a_search_finds(region: Any) -> None:
    from fastapi.testclient import TestClient

    from pheasant.telemetry.interactions import TRACING

    app = region["app"]
    engine = app.state.engine
    state = engine.state
    root: Path = region["root"]

    traces = {"sess-a": "a" * 32, "sess-b": "b" * 32}
    parents = {"sess-a": "1" * 16, "sess-b": "2" * 16}

    with TestClient(app) as client:
        with _Phase("search"):
            for session in ("sess-a", "sess-b"):
                for query in ("router rollout", "router canary", "vault seal rotation"):
                    response = client.post(
                        "/search",
                        json={"query": query, "mode": "hybrid", "max_results": 5},
                        headers={
                            "X-Pheasant-Session": session,
                            "X-Pheasant-Principal": "user:ada",
                            "traceparent": f"00-{traces[session]}-{parents[session]}-01",
                        },
                    )
                    assert response.status_code == 200
            buffer = app.state.interaction_buffer
            assert buffer is not None, "observation is enabled; there must be a buffer"
            assert buffer.sink_name == "queue"
            buffer.flush()

        log_q = app.state.log_queue
        assert log_q is not None
        depth = log_q.depth()
        assert depth["pending"] >= 1, "nothing reached the log queue"

        with _Phase("drain"):
            written = drain(log_q, lambda task: lq.handle_batch(state, task), owner="logger-1")
        assert sum(written) >= 6
        hot = lq.hot_row_count(state)
        assert hot >= 6

        rows = [
            dict(row)
            for row in state.rows(
                "SELECT trace_id, span_id, parent_span_id, session_id, principal, modality, "
                "query_text, result_ids_json, result_paths_json, result_count, duration_ms, "
                "started_at, status FROM interaction_events WHERE operation='/search' "
                "ORDER BY started_at",
                (),
            )
        ]
        assert len(rows) >= 6
        for row in rows:
            assert row["trace_id"] and row["span_id"] and row["started_at"]
            assert row["duration_ms"] is not None
            assert row["principal"] == "user:ada"
            assert row["modality"] == "api"
        assert {row["trace_id"] for row in rows} == set(traces.values())
        assert all(row["parent_span_id"] for row in rows)
        assert TRACING.enabled is False

        answered = [row for row in rows if row["query_text"] == "router rollout"]
        assert answered and json.loads(answered[0]["result_paths_json"] or "[]"), (
            "the corpus should answer this one"
        )

        keys = json.loads(answered[0]["result_ids_json"] or "[]")
        assert keys, "an answered search must record the ids it returned"
        resolved = client.get("/nodes/content", params={"node_id": keys[0]})
        assert resolved.status_code == 200, keys[0]
        assert "pheasant-flock" in (resolved.json()["content"] or ""), (
            f"the key {keys[0]} does not address the text the search returned"
        )

        state.execute(
            "UPDATE interaction_events SET started_at=?", ("2020-03-04T05:06:07.000000Z",)
        )
        with _Phase("roll"):
            report = lq.roll(
                state, region["config"].observability.interactions, exports_path=root / "exports"
            )
        assert report["rolled"] == hot
        assert report["disposition"] == "cold"
        assert lq.hot_row_count(state) == 0, "the hot store must be emptied by the roll"
        partitions = sorted((root / "exports" / "interactions").glob("dt=*"))
        assert [p.name for p in partitions] == ["dt=2020-03-04"]

        duckdb = pytest.importorskip("duckdb")
        with _Phase("cold_read"):
            connection = duckdb.connect(":memory:")
            cold = connection.execute(
                "SELECT count(*), count(DISTINCT session_id), count(DISTINCT trace_id) "
                f"FROM read_parquet('{(root / 'exports').as_posix()}/interactions/**/*.parquet')"
            ).fetchone()
        assert cold[0] == hot
        assert cold[1] == 2, "both sessions survived the round trip through Parquet"
        assert cold[2] == 2, "both traces survived it too"

        from pheasant.telemetry.interactions import COLUMNS

        replayed = connection.execute(
            f"SELECT {','.join(COLUMNS)} FROM read_parquet("
            f"'{(root / 'exports').as_posix()}/interactions/**/*.parquet')"
        ).fetchall()
        assert len(replayed) == hot
        with state.conn:
            for record in replayed:
                state.conn.execute(
                    f"INSERT INTO interaction_events({','.join(COLUMNS)}) "
                    f"VALUES({','.join('?' for _ in COLUMNS)}) ON CONFLICT (id) DO NOTHING",
                    tuple(record),
                )
        assert lq.hot_row_count(state) == hot

        with _Phase("formation"):
            digests = run_session_digests(engine)
            candidates = run_candidate_rules(engine)
        assert len(digests["created"]) == 2, "one digest per session"
        assert candidates["open"] >= 1, "the rules proposed nothing from six real searches"

        proposals = state.list_memory_candidates()
        gaps = [c for c in proposals if c["rule_id"] == "retrieval-gap-v1"]
        assert gaps, "a question nothing answered should have been noticed"

        with _Phase("promote"):
            promoted = admit(engine, gaps[0]["id"], admitted_by="user:ada")
        store = MemoryStore(memory_source(region["config"], state).path)
        record = next(r for r in store.list_records() if r.record_id == promoted["record_id"])
        assert "vault seal rotation" in record.text
        assert "formed" in record.tags

        with _Phase("index_memory"):
            engine.sync_source("agent-memory", "full")
        projected = state.rows(
            "SELECT record_id, scope, kind FROM memory_records WHERE record_id=?",
            (promoted["record_id"],),
        )
        assert projected, "a promoted record must reach the projection like any other"

        with _Phase("recall"):
            found = client.post(
                "/search",
                json={"query": "vault seal rotation", "mode": "hybrid", "max_results": 10},
                headers={"X-Pheasant-Session": "sess-c"},
            )
        assert found.status_code == 200
        hits = found.json()["results"]
        memories = [hit for hit in hits if hit.get("memory")]
        assert memories, "no formed memory was returned by search"
        returned = {hit["memory"]["record_id"] for hit in memories}
        assert promoted["record_id"] in returned, (
            f"the promoted record is not in {sorted(returned)}"
        )
        promoted_hit = next(
            hit for hit in memories if hit["memory"]["record_id"] == promoted["record_id"]
        )
        assert promoted_hit["memory"]["scope"] == "org"
        assert promoted_hit["memory"]["asserted_at"]

        _report()


def _report() -> None:
    total = round(sum(TIMINGS.values()), 1)
    lines = [f"{name}={value}ms" for name, value in TIMINGS.items()]
    print(f"\nmemory round trip: {' '.join(lines)} total={total}ms")
    target = os.environ.get("PHEASANT_ROUNDTRIP_REPORT")
    if target:
        Path(target).write_text(
            json.dumps(
                {
                    "generated_at": datetime.now(UTC)
                    .isoformat(timespec="seconds")
                    .replace("+00:00", "Z"),
                    "phases_ms": TIMINGS,
                    "total_ms": total,
                },
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
