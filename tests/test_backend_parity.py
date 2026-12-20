from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import Any

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.search.hybrid import HybridSearch
from pheasant.search.text_store import SearchStore, corpus_vocabulary
from pheasant.sync.engine import SyncEngine

DSN = os.environ.get("PHEASANT_TEST_POSTGRES_DSN", "").strip()

postgres = pytest.mark.skipif(
    not DSN,
    reason="set PHEASANT_TEST_POSTGRES_DSN to a throwaway database to run backend parity",
)

GOLD: list[tuple[str, str]] = [
    ("gateway restarts nightly", "runbook.md"),
    ("readme install configure", "README.md"),
    ("invoices generated monthly", "billing.md"),
    ("deploy gateway", "deploy-gateway.md"),
]


POSTGRES_RANK_RESIDUAL = {"deploy gateway"}


def _corpus(root: Path) -> Path:
    workspace = root / "docs"
    workspace.mkdir(parents=True)
    (workspace / "README.md").write_text(
        "# Project README\n\nHow to install and configure the gateway.\n", encoding="utf-8"
    )
    (workspace / "runbook.md").write_text(
        "# Kestrel Runbook\n\nThe gateway restarts nightly at 0300 UTC.\n"
        "Escalate to the on-call rota if it fails twice.\n",
        encoding="utf-8",
    )
    (workspace / "billing.md").write_text(
        "# Billing\n\nInvoices are generated monthly by the finance service.\n", encoding="utf-8"
    )
    (workspace / "deploy-gateway.md").write_text(
        "# Deployment\n\nRun the rollout script and wait for the health check.\n",
        encoding="utf-8",
    )
    (workspace / "notes.md").write_text(
        "# Notes\n\n"
        + "The gateway deploy notes mention deploy and gateway repeatedly. " * 6
        + "\n",
        encoding="utf-8",
    )
    return workspace


def _config(
    root: Path, workspace: Path, backend: str, lexical_index: str | None = None
) -> PheasantConfig:
    data: dict[str, Any] = {
        "pheasant": {
            "name": "parity",
            "state_path": str(root / f"state-{backend}"),
            "workspace_root": str(root),
            "exports_path": str(root / "exports"),
        },
        "storage": {"graph_snapshots": False},
        "sync": {"watcher": {"enabled": False}, "scheduler": {"enabled": False}},
        "sources": [
            {
                "name": "docs",
                "type": "markdown_folder",
                "path": str(workspace),
                "include": ["**/*.md"],
            }
        ],
    }
    if backend == "postgres":
        data["storage"]["backend"] = "postgres"
        data["storage"]["dsn_env"] = "PHEASANT_DATABASE_URL"
    if lexical_index:
        data["storage"]["lexical_index"] = lexical_index
    return PheasantConfig.model_validate(data)


def _index(
    root: Path, workspace: Path, backend: str, lexical_index: str | None = None
) -> dict[str, Any]:
    config = _config(root, workspace, backend, lexical_index)
    engine = SyncEngine(config)
    try:
        result = engine.sync_source("docs", "full")
        state = engine.state
        search = HybridSearch(SearchStore(state))
        ranked = {
            query: [
                hit.get("relative_path")
                for hit in search.search_context(config.knowledge_base_id, query, "text", 5)[
                    "results"
                ]
            ]
            for query, _ in GOLD
        }
        return {
            "counts": {
                "artifacts": len(state.rows("SELECT id FROM artifacts")),
                "chunks": len(state.rows("SELECT id FROM chunks")),
                "fts": len(state.rows("SELECT chunk_id FROM chunks_fts")),
                "indexed": result.indexed_artifacts,
                "nodes": result.graph_nodes,
                "edges": result.graph_edges,
            },
            "artifact_ids": sorted(str(r["id"]) for r in state.rows("SELECT id FROM artifacts")),
            "chunk_ids": sorted(str(r["id"]) for r in state.rows("SELECT id FROM chunks")),
            "ranked": ranked,
            "vocabulary": corpus_vocabulary(state, limit=24),
        }
    finally:
        engine.close()


@postgres
def test_cold_row_writer_preserves_resident_enrichment_on_postgres(
    tmp_path, monkeypatch, database_variable
):
    from tests.test_row_writer import _content

    workspace = _corpus(tmp_path)
    sqlite = SyncEngine(_config(tmp_path, workspace, "sqlite"))
    cold = _config(tmp_path, workspace, "postgres")
    cold.storage.dsn_env = database_variable()
    pg = SyncEngine(cold, defer_persisted_graph_load=True)
    monkeypatch.setattr(pg.graph_store, "load", lambda *_: pytest.fail("whole graph loaded"))
    try:
        for engine in (sqlite, pg):
            engine.sync_source("docs", "incremental")
        assert _content(pg) == _content(sqlite)
        (workspace / "runbook.md").write_text("# Updated Runbook\n\nSee [billing](billing.md).\n")
        for engine in (sqlite, pg):
            engine.sync_source("docs", "incremental")
        assert _content(pg) == _content(sqlite)
        before = pg.graph_store.published_generation("parity")["generation_id"]
        pg.reload_graph()
        assert pg.sync_source("docs", "incremental").indexed_artifacts == 0
        assert pg.graph_store.published_generation("parity")["generation_id"] == before
    finally:
        sqlite.close()
        pg.close()


@postgres
def test_streamed_postgres_snapshot_pins_one_generation(tmp_path, monkeypatch):
    from tests.test_snapshot_stream import assert_snapshot_consistency

    workspace = _corpus(tmp_path)
    engine = SyncEngine(_config(tmp_path, workspace, "postgres"), defer_persisted_graph_load=True)
    try:
        assert_snapshot_consistency(engine, monkeypatch)
    finally:
        engine.close()


@pytest.fixture()
def both(tmp_path: Path) -> dict[str, dict[str, Any]]:
    workspace = _corpus(tmp_path)
    return {
        "sqlite": _index(tmp_path, workspace, "sqlite"),
        "postgres": _index(tmp_path, workspace, "postgres"),
        "tsvector": _index(tmp_path, workspace, "postgres", "tsvector"),
    }


@postgres
def test_corpus_size_comes_from_the_planner_estimate_once_it_exists(tmp_path: Path) -> None:
    from pheasant.persistence import pg_driver
    from pheasant.search.text_store import _postgres_total_chunks

    workspace = _corpus(tmp_path)
    engine = SyncEngine(_config(tmp_path, workspace, "postgres"))
    try:
        engine.sync_source("docs", "full")
        real = len(engine.state.rows("SELECT chunk_id FROM chunks_fts"))
        assert real > 0

        with pg_driver.connect(os.environ["PHEASANT_DATABASE_URL"], autocommit=True) as conn:
            conn.query("UPDATE pg_class SET reltuples = -1 WHERE oid = 'chunks_fts'::regclass")
        assert _postgres_total_chunks(engine.state) == real

        with pg_driver.connect(os.environ["PHEASANT_DATABASE_URL"], autocommit=True) as conn:
            conn.query("ANALYZE chunks_fts")
        estimate = _postgres_total_chunks(engine.state)
        assert estimate == real, f"planner estimate {estimate} disagrees with {real}"

        search = HybridSearch(SearchStore(engine.state))
        hits = search.search_context(engine.config.knowledge_base_id, "invoices", "text", 5)
        assert [h.get("relative_path") for h in hits["results"]][:1] == ["billing.md"]
    finally:
        engine.close()


@postgres
def test_a_second_sync_is_zero_work_on_postgres_too(tmp_path: Path) -> None:
    workspace = _corpus(tmp_path)
    config = _config(tmp_path, workspace, "postgres")
    engine = SyncEngine(config)
    try:
        first = engine.sync_source("docs", "full")
        second = engine.sync_source("docs", "incremental")
        assert first.indexed_artifacts == 5
        assert second.indexed_artifacts == 0
        assert second.skipped_artifacts == 5
    finally:
        engine.close()


def _export(root: Path, workspace: Path, backend: str) -> Path:
    from pheasant import analytics

    config = _config(root, workspace, backend)
    out = root / f"export-{backend}"
    engine = SyncEngine(config)
    try:
        engine.sync_source("docs", "full")
        analytics.export_parquet(
            engine.state,
            out_dir=out,
            kb_id=config.knowledge_base_id,
            graph=engine.graph_builder.graph,
            backend=engine.state.dialect.name,
        )
    finally:
        engine.close()
    return out


_RUN_TIMESTAMPS = {
    "last_indexed_at",
    "mtime",
    "created_at",
    "updated_at",
    "started_at",
    "finished_at",
    "details_json",
    "last_used_at",
    "attributes",
}


@postgres
def test_export_reports_an_unsynced_postgres_database_actionably(tmp_path: Path) -> None:
    from pheasant.analytics import StateUnavailable, open_state

    config = _config(tmp_path, tmp_path / "docs", "postgres")
    with postgres_dropped_tables(config):
        with pytest.raises(StateUnavailable, match="Run `pheasant sync` first"):
            open_state(config)


@contextlib.contextmanager
def postgres_dropped_tables(config: Any):
    from pheasant.persistence.state_store import StateStore

    state = StateStore.from_config(config)
    try:
        for table in ("chunks_fts", "chunks", "artifacts", "sources", "knowledge_bases"):
            state.backend.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
        state.backend.commit()
    finally:
        state.close()
    yield


def _memory_config(root: Path, **memory_settings: Any) -> PheasantConfig:
    (root / "memory").mkdir(exist_ok=True)
    data: dict[str, Any] = {
        "pheasant": {
            "name": "pgmem",
            "state_path": str(root / "state"),
            "workspace_root": str(root),
            "exports_path": str(root / "exports"),
        },
        "storage": {"backend": "postgres", "dsn_env": "PHEASANT_DATABASE_URL"},
        "sync": {"watcher": {"enabled": False}, "scheduler": {"enabled": False}},
        "memory": memory_settings,
        "sources": [{"name": "agent-memory", "type": "memory", "path": "memory"}],
    }
    return PheasantConfig.model_validate(data)


@postgres
def test_targeted_archive_survives_the_memory_records_artifact_fk(tmp_path: Path) -> None:
    from pheasant.artifacts.maintenance import run_memory_maintenance
    from pheasant.mcp_server.tools import PheasantTools

    config = _memory_config(tmp_path)
    tools = PheasantTools(config)
    try:
        old = tools.memory_write("pgmem", "The paydb service runs in us-east-2.", scope="org")[
            "record"
        ]
        tools.memory_write(
            "pgmem",
            "The paydb service now runs in eu-west-1.",
            scope="org",
            supersedes=old["record_id"],
        )

        result = run_memory_maintenance(tools.engine)
        assert result is not None
        assert result["report"]["archived_superseded"] == [old["record_id"]]
        assert result["sync"]["removed"] == [old["record_id"]]
    finally:
        tools.engine.close()


@postgres
def test_compaction_and_scope_budgets_run_against_postgres(tmp_path: Path) -> None:
    from pheasant.artifacts.maintenance import run_memory_maintenance
    from pheasant.mcp_server.tools import PheasantTools

    config = _memory_config(tmp_path, compaction_enabled=True, session_max_records=1)
    tools = PheasantTools(config)
    try:
        tools.memory_write(
            "pgmem",
            "The paydb service runs in us-east-2 and is owned by ada.",
            scope="org",
            subject="paydb",
        )
        tools.memory_write(
            "pgmem",
            "The paydb service runs in us-east-2 and is owned by ada, per the latest inventory.",
            scope="org",
            subject="paydb",
        )
        tools.memory_write("pgmem", "Session scratch note alpha.", scope="session")
        tools.memory_write("pgmem", "Session scratch note beta.", scope="session")

        result = run_memory_maintenance(tools.engine)
        assert result is not None
        assert result.get("compaction", {}).get("subsumed")
        assert result.get("pruned")

        again = run_memory_maintenance(tools.engine)
        assert not again.get("compaction", {}).get("subsumed")
    finally:
        tools.engine.close()


@postgres
def test_the_evaluation_plane_runs_a_whole_batch_against_postgres(tmp_path: Path) -> None:
    import pheasant.evaluation as evaluation
    from pheasant.evaluation import store as evaluation_store
    from pheasant.sync.log_queue import write_events
    from pheasant.telemetry.interactions import InteractionEvent

    workspace = _corpus(tmp_path)
    config = _config(tmp_path, workspace, "postgres")
    config.evaluation.enabled = True
    config.evaluation.proof.minimum_eligible_queries = 1
    config.evaluation.proof.minimum_evidenced_queries = 1
    config.evaluation.proof.minimum_independent_interactions = 1
    config.evaluation.proof.maximum_single_query_proof_share = 1.0
    config.evaluation.cohorts.anchor_minimum_queries = 2

    engine = SyncEngine(config)
    try:
        engine.sync_source("docs", "full")
        state = engine.state
        artifacts = {
            str(row["relative_path"]): str(row["id"])
            for row in state.rows("SELECT id, relative_path FROM artifacts")
        }

        queries = [
            "how do I deploy the gateway",
            "when does the gateway restart",
            "who generates invoices",
            "where is the rollout script",
        ]
        write_events(
            state,
            [
                InteractionEvent(
                    kb_id=config.knowledge_base_id,
                    operation="/search",
                    modality="ui",
                    principal="user:ada",
                    session_id=f"s{index % 2}",
                    trace_id=f"{index:032x}",
                    span_id=f"{index:016x}",
                    started_at=f"2026-01-01T00:00:{index:02d}.000000Z",
                    status="ok",
                    duration_ms=7.0,
                    query_text=query,
                    result_paths=["runbook.md"],
                    result_ids=[artifacts["runbook.md"]],
                    result_count=1,
                    top_score=0.7,
                )
                for index, query in enumerate(queries)
            ],
        )
        for index, (query, path, event) in enumerate(
            [
                (queries[0], "deploy-gateway.md", "explicit_accept"),
                (queries[0], "notes.md", "explicit_reject"),
                (queries[1], "runbook.md", "selected"),
                (queries[2], "billing.md", "downstream_success"),
            ]
        ):
            evaluation.record_evidence(
                state,
                config,
                query=query,
                target_id=artifacts[path],
                event_type=event,
                principal="user:ada",
                session_id=f"s{index % 2}",
                interaction_id=f"call-{index}",
            )

        first = evaluation.run(engine)
        assert first.status == "completed"
        assert first.gates_passed, [g.as_dict() for g in first.gates if not g.passed]
        assert first.report["health_vector"]["evidence_coverage"]["value"]

        metric_rows = state.rows("SELECT COUNT(*) AS c FROM evaluation_metrics")[0]["c"]
        second = evaluation.run(engine)
        assert second.snapshot_id == first.snapshot_id
        assert second.run_id == first.run_id
        assert state.rows("SELECT COUNT(*) AS c FROM evaluation_snapshots")[0]["c"] == 1
        assert state.rows("SELECT COUNT(*) AS c FROM evaluation_proofs")[0]["c"] == 4
        assert state.rows("SELECT COUNT(*) AS c FROM evaluation_metrics")[0]["c"] == metric_rows

        evaluation.record_evidence(
            state,
            config,
            query=queries[0],
            target_id=artifacts["deploy-gateway.md"],
            event_type="explicit_accept",
            principal="user:ada",
            session_id="s0",
            interaction_id="call-0",
        )
        assert state.rows("SELECT COUNT(*) AS c FROM evaluation_proofs")[0]["c"] == 4

        assert evaluation.latest_report(state, config.knowledge_base_id) is not None
        assert len(evaluation_store.list_runs(state, config.knowledge_base_id)) == 1
        assert len(evaluation_store.list_cohorts(state, config.knowledge_base_id)) >= 4
        assert evaluation.trend(
            state,
            config.knowledge_base_id,
            "known_positive_reciprocal_rank",
            cohort_name="anchor",
            variant_id="B5",
        )
    finally:
        engine.close()


@postgres
def test_the_evaluation_progress_columns_reach_a_pre_existing_postgres_table(
    tmp_path: Path,
) -> None:
    from pheasant.persistence.paths import StatePaths
    from pheasant.persistence.state_store import SCHEMA_VERSION, StateStore

    config = _config(tmp_path, _corpus(tmp_path), "postgres")
    paths = StatePaths.from_config(config)
    paths.ensure()
    state = StateStore.from_config(config)
    try:
        state.migrate()
        state.conn.execute("DROP TABLE IF EXISTS evaluation_runs")
        state.conn.execute(
            "CREATE TABLE evaluation_runs ("
            "run_id TEXT PRIMARY KEY, kb_id TEXT NOT NULL, snapshot_id TEXT NOT NULL, "
            "started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL, "
            "mode TEXT NOT NULL DEFAULT 'current_state', config_digest TEXT NOT NULL, "
            "gates_passed INTEGER NOT NULL DEFAULT 1, report_json TEXT)"
        )
        state.conn.execute(
            "INSERT INTO evaluation_runs(run_id, kb_id, snapshot_id, started_at, status, "
            "config_digest) VALUES('run-legacy','parity','kb-x','2026-01-01T00:00:00Z',"
            "'completed','c')"
        )
        state.conn.execute(
            "INSERT INTO pheasant_schema_meta(key, value, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("core", SCHEMA_VERSION, "2026-01-01T00:00:00Z"),
        )
        state.conn.commit()
        before = state.backend.table_columns("evaluation_runs")
        assert "heartbeat_at" not in before

        state.migrate()

        after = state.backend.table_columns("evaluation_runs")
        assert {"phase", "heartbeat_at", "attempts", "total_units"} <= set(after)
        row = dict(state.rows("SELECT * FROM evaluation_runs WHERE run_id='run-legacy'")[0])
        assert row["status"] == "completed"

        from pheasant.evaluation import store as evaluation_store

        evaluation_store.heartbeat_run(
            state,
            run_id="run-legacy",
            now="2026-02-02T00:00:00Z",
            phase="replay",
            completed_units=3,
        )
        status = evaluation_store.run_status(state, "run-legacy")
        assert status is not None
        assert status["phase"] == "replay"
        assert status["completed_units"] == 3
    finally:
        state.close()


@postgres
def test_a_killed_batch_frees_its_lease_on_postgres(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    from pheasant.evaluation import store as evaluation_store
    from pheasant.evaluation.runner import EVALUATION_LEASE, reclaim_interrupted_runs

    def ago(seconds: float) -> str:
        return (
            (datetime.now(UTC) - timedelta(seconds=seconds))
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z")
        )

    config = _config(tmp_path, _corpus(tmp_path), "postgres")
    config.evaluation.enabled = True
    engine = SyncEngine(config)
    try:
        engine.sync_source("docs", "full")
        state = engine.state
        kb_id = config.knowledge_base_id

        stopped = ago(25.0)
        evaluation_store.open_run(
            state,
            run_id="run-killed",
            kb_id=kb_id,
            snapshot_id="kb-x",
            started_at=ago(55.0),
            mode="current_state",
            config_digest="c",
            owner="dead-host:1",
            total_units=36,
        )
        evaluation_store.heartbeat_run(
            state,
            run_id="run-killed",
            now=stopped,
            phase="replay",
            detail="anchor/B3",
            completed_units=7,
        )
        state.conn.execute(
            "INSERT INTO source_leases(source_id, owner, acquired_at, heartbeat_at) "
            "VALUES(?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
            "owner=excluded.owner, acquired_at=excluded.acquired_at, "
            "heartbeat_at=excluded.heartbeat_at",
            (EVALUATION_LEASE, "dead-host:1", stopped, stopped),
        )
        state.conn.commit()

        assert reclaim_interrupted_runs(state, kb_id, stale_after_seconds=20.0) == ["run-killed"]
        assert evaluation_store.run_status(state, "run-killed")["status"] == "interrupted"
        assert not state.rows(
            "SELECT owner FROM source_leases WHERE source_id=?", (EVALUATION_LEASE,)
        )
    finally:
        engine.close()
