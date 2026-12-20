from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import pheasant.evaluation as evaluation
from pheasant.evaluation import store as evaluation_store
from pheasant.evaluation.replay import QueryReplay, ReplayEngine, VariantReplay
from pheasant.evaluation.runner import EVALUATION_LEASE, reclaim_interrupted_runs
from pheasant.evaluation.variants import default_matrix
from tests.test_evaluation_batch import _artifact, _engine, _seed


class Killed(RuntimeError): ...


@pytest.fixture()
def seeded(tmp_path: Path):
    engine = _engine(tmp_path)
    _seed(engine)
    try:
        yield engine
    finally:
        engine.close()


def _interrupt_after(monkeypatch: pytest.MonkeyPatch, replays: int) -> dict[str, int]:
    counter = {"n": 0}
    real = ReplayEngine.replay_variant

    def flaky(self: Any, cohort: Any, variant: Any) -> Any:
        counter["n"] += 1
        if counter["n"] > replays:
            raise Killed("container stopped")
        return real(self, cohort, variant)

    monkeypatch.setattr(ReplayEngine, "replay_variant", flaky)
    return counter


def test_progress_is_readable_from_another_process(seeded: Any, tmp_path: Path) -> None:
    from pheasant.persistence.state_store import StateStore

    outcome = evaluation.run(seeded)
    other = StateStore.from_config(seeded.config)
    try:
        seen = evaluation.progress(other, "kb")
        assert seen["run_id"] == outcome.run_id
        assert seen["status"] == "completed"
        assert seen["total_units"] == seen["completed_units"] > 0
        assert seen["fraction"] == 1.0
    finally:
        other.close()


def test_progress_records_the_phase_and_the_units_as_it_goes(
    seeded: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed: list[dict[str, Any]] = []
    real = ReplayEngine.replay_variant

    def watching(self: Any, cohort: Any, variant: Any) -> Any:
        row = evaluation_store.active_run(seeded.state, "kb")
        if row:
            observed.append(row)
        return real(self, cohort, variant)

    monkeypatch.setattr(ReplayEngine, "replay_variant", watching)
    evaluation.run(seeded)

    assert observed, "no in-flight progress was visible at all"
    assert {row["status"] for row in observed} == {"running"}
    assert any(row["phase"] == "replay" for row in observed)
    units = [row["completed_units"] for row in observed]
    assert units == sorted(units)
    assert units[-1] > units[0]
    assert all(row["completed_units"] <= row["total_units"] for row in observed)
    assert any("/" in (row["phase_detail"] or "") for row in observed)


def test_a_finished_run_reports_its_terminal_status_not_a_phase(seeded: Any) -> None:
    outcome = evaluation.run(seeded)
    status = evaluation_store.run_status(seeded.state, outcome.run_id)
    assert status is not None
    assert status["status"] == "completed"
    assert status["phase"] == "completed"
    assert status["active"] is False
    assert status["finished_at"]


def test_a_stale_run_is_reclaimed_as_interrupted(seeded: Any) -> None:
    evaluation_store.open_run(
        seeded.state,
        run_id="run-zombie",
        kb_id="kb",
        snapshot_id="kb-x",
        started_at="2026-01-01T00:00:00Z",
        mode="current_state",
        config_digest="c",
        owner="dead-host:1",
        total_units=36,
    )
    evaluation_store.heartbeat_run(
        seeded.state,
        run_id="run-zombie",
        now="2026-01-01T00:00:10Z",
        phase="replay",
        detail="anchor/B3",
        completed_units=11,
    )
    assert evaluation_store.active_run(seeded.state, "kb")["run_id"] == "run-zombie"

    assert reclaim_interrupted_runs(seeded.state, "kb") == ["run-zombie"]
    after = evaluation_store.run_status(seeded.state, "run-zombie")
    assert after["status"] == "interrupted"
    assert after["error"]
    assert after["completed_units"] == 11
    assert after["fraction"] == pytest.approx(11 / 36, abs=1e-3)
    assert evaluation_store.active_run(seeded.state, "kb") is None


def test_a_live_run_is_never_reclaimed(seeded: Any) -> None:
    from pheasant.evaluation.contracts import utc_now

    now = utc_now()
    evaluation_store.open_run(
        seeded.state,
        run_id="run-live",
        kb_id="kb",
        snapshot_id="kb-x",
        started_at=now,
        mode="current_state",
        config_digest="c",
        owner="me:1",
    )
    evaluation_store.heartbeat_run(
        seeded.state, run_id="run-live", now=now, phase="replay", completed_units=1
    )
    assert reclaim_interrupted_runs(seeded.state, "kb") == []
    assert evaluation_store.run_status(seeded.state, "run-live")["status"] == "running"


def test_the_heartbeat_keeps_a_long_phase_alive(
    seeded: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(evaluation_store, "RUN_HEARTBEAT_SECONDS", 0.05)
    monkeypatch.setattr(evaluation_store, "MINIMUM_RUN_HEARTBEAT_SECONDS", 0.01)
    beats: list[str] = []
    real = ReplayEngine.replay_variant

    def slow(self: Any, cohort: Any, variant: Any) -> Any:
        import time

        before = evaluation_store.active_run(seeded.state, "kb")
        time.sleep(0.2)
        after = evaluation_store.active_run(seeded.state, "kb")
        if before and after and after["heartbeat_at"] != before["heartbeat_at"]:
            beats.append(after["heartbeat_at"])
        return real(self, cohort, variant)

    monkeypatch.setattr(ReplayEngine, "replay_variant", slow)
    evaluation.run(seeded)
    assert beats, "the heartbeat never fired inside a replay"


def test_a_crash_marks_the_run_failed_with_its_reason(
    seeded: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _interrupt_after(monkeypatch, replays=2)
    with pytest.raises(Killed):
        evaluation.run(seeded)

    rows = seeded.state.rows("SELECT run_id, status, error FROM evaluation_runs")
    assert len(rows) == 1
    assert rows[0]["status"] == "failed"
    assert "Killed" in str(rows[0]["error"])
    assert evaluation_store.active_run(seeded.state, "kb") is None


def test_an_interrupted_batch_resumes_instead_of_starting_over(
    seeded: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _interrupt_after(monkeypatch, replays=3)
    with pytest.raises(Killed):
        evaluation.run(seeded)
    assert seeded.state.rows("SELECT COUNT(*) AS c FROM evaluation_replays")[0]["c"] == 3

    monkeypatch.undo()
    second = _interrupt_after(monkeypatch, replays=10_000)
    outcome = evaluation.run(seeded)

    assert outcome.status == "completed"
    assert outcome.attempts == 2
    assert outcome.resumed_replays == 3
    assert second["n"] == 33
    assert seeded.state.rows("SELECT COUNT(*) AS c FROM evaluation_runs")[0]["c"] == 1


def test_checkpoints_are_cleared_only_once_the_report_is_committed(
    seeded: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _interrupt_after(monkeypatch, replays=2)
    with pytest.raises(Killed):
        evaluation.run(seeded)
    assert seeded.state.rows("SELECT COUNT(*) AS c FROM evaluation_replays")[0]["c"] == 2

    monkeypatch.undo()
    evaluation.run(seeded)
    assert seeded.state.rows("SELECT COUNT(*) AS c FROM evaluation_replays")[0]["c"] == 0


def test_a_resumed_run_computes_the_same_numbers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fresh_database: Callable[[], str]
) -> None:
    straight = _engine(tmp_path / "a")
    _seed(straight)
    try:
        clean = evaluation.run(straight).report["health_vector"]
    finally:
        straight.close()

    with pytest.MonkeyPatch.context() as scoped:
        scoped.setenv("PHEASANT_DATABASE_URL", fresh_database())
        interrupted = _engine(tmp_path / "b")
    _seed(interrupted)
    try:
        _interrupt_after(monkeypatch, replays=5)
        with pytest.raises(Killed):
            evaluation.run(interrupted)
        monkeypatch.undo()
        resumed_outcome = evaluation.run(interrupted)
    finally:
        interrupted.close()

    assert resumed_outcome.resumed_replays == 5
    assert {k: v["value"] for k, v in resumed_outcome.report["health_vector"].items()} == {
        k: v["value"] for k, v in clean.items()
    }


def test_a_checkpoint_round_trips_everything_the_metrics_read() -> None:
    variant = next(v for v in default_matrix() if v.variant_id == "B5")
    original = VariantReplay(variant=variant, cohort_id="cohort-1")
    original.results["q1"] = QueryReplay(
        query_id="q1",
        variant_id="B5",
        text="where is invoice retry configured",
        ranked_ids=["a", "b", "c"],
        ranked_paths=["a.md", "b.md", "c.md"],
        memory_record_ids=["mem-1"],
        scores={"a": 0.031, "b": 0.02},
        contributing_arms={"a": ["text", "vector"], "b": ["text"]},
        result_count=3,
        duration_ms=12.5,
        steering_applied={"aliases": {"invoice retry": ["InvoiceRetryPolicy"]}},
    )
    original.results["q2"] = QueryReplay(
        query_id="q2", variant_id="B5", text="broken", failed="RuntimeError: boom"
    )
    original.failures["q2"] = "RuntimeError: boom"

    restored = VariantReplay.from_dict(variant, json.loads(json.dumps(original.as_dict())))

    assert restored.cohort_id == original.cohort_id
    assert restored.failures == original.failures
    assert restored.completed_ids == original.completed_ids
    assert restored.latencies() == original.latencies()
    for query_id, source in original.results.items():
        target = restored.results[query_id]
        assert target.ranked_ids == source.ranked_ids
        assert target.ranked_paths == source.ranked_paths
        assert target.memory_record_ids == source.memory_record_ids
        assert target.scores == source.scores
        assert target.contributing_arms == source.contributing_arms
        assert target.rank_of("a") == source.rank_of("a")
        assert target.failed == source.failed


def test_a_completed_run_is_never_rewritten(seeded: Any) -> None:
    first = evaluation.run(seeded)
    claim = evaluation_store.open_run(
        seeded.state,
        run_id=first.run_id,
        kb_id="kb",
        snapshot_id=first.snapshot_id,
        started_at="2026-05-05T00:00:00Z",
        mode="current_state",
        config_digest="c",
    )
    assert claim["claimed"] is False
    assert claim["resumed"] is False
    assert claim["previous_status"] == "completed"
    assert evaluation_store.run_status(seeded.state, first.run_id)["status"] == "completed"


def test_a_first_attempt_does_not_claim_to_be_a_recovery(seeded: Any) -> None:
    claim = evaluation_store.open_run(
        seeded.state,
        run_id="run-new",
        kb_id="kb",
        snapshot_id="kb-x",
        started_at="2026-01-01T00:00:00Z",
        mode="current_state",
        config_digest="c",
    )
    assert claim == {"claimed": True, "resumed": False, "attempts": 1, "previous_status": ""}


def test_the_http_status_endpoint_reports_a_reclaimed_run(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from pheasant.api.app import create_app
    from tests.test_evaluation_batch import _write_config

    config, path = _write_config(tmp_path)
    app = create_app(config, config_path=str(path))
    engine = app.state.engine
    engine.sync_source("docs", "full")
    _seed(engine)

    with TestClient(app) as client:
        empty = client.get("/evaluation/status").json()
        assert empty["status"] == "none"
        assert empty["enabled"] is True

        evaluation_store.open_run(
            engine.state,
            run_id="run-zombie",
            kb_id="kb",
            snapshot_id="kb-x",
            started_at="2026-01-01T00:00:00Z",
            mode="current_state",
            config_digest="c",
            owner="dead:1",
            total_units=12,
        )
        evaluation_store.heartbeat_run(
            engine.state,
            run_id="run-zombie",
            now="2026-01-01T00:00:05Z",
            phase="replay",
            completed_units=4,
        )
        running = client.get("/evaluation/status").json()
        assert running["status"] == "running"
        assert running["fraction"] == pytest.approx(4 / 12, abs=1e-3)

        reclaim_interrupted_runs(engine.state, "kb")
        after = client.get("/evaluation/status").json()
        assert after["status"] == "interrupted"
        assert after["completed_units"] == 4
        assert after["error"]


def test_a_reclaimed_run_is_closed_out_at_api_startup(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from pheasant.api.app import create_app
    from tests.test_evaluation_batch import _write_config

    config, path = _write_config(tmp_path)
    first = create_app(config, config_path=str(path))
    engine = first.state.engine
    engine.sync_source("docs", "full")
    evaluation_store.open_run(
        engine.state,
        run_id="run-zombie",
        kb_id="kb",
        snapshot_id="kb-x",
        started_at="2026-01-01T00:00:00Z",
        mode="current_state",
        config_digest="c",
        owner="stopped-container:1",
    )
    engine.close()

    restarted = create_app(config, config_path=str(path))
    with TestClient(restarted) as client:
        assert client.get("/evaluation/status").json()["status"] == "interrupted"
    restarted.state.engine.close()


def test_the_mcp_facade_starts_and_watches_a_run(tmp_path: Path) -> None:
    from pheasant.mcp_server.tools import PheasantTools
    from tests.test_evaluation_batch import _write_config

    config, path = _write_config(tmp_path)
    tools = PheasantTools(config)
    tools.engine.sync_source("docs", "full")
    _seed(tools.engine)
    try:
        idle = tools.get_evaluation_status("kb")
        assert idle["status"] == "none"

        outcome = evaluation.run(tools.engine)
        watched = tools.get_evaluation_status("kb")
        assert watched["run_id"] == outcome.run_id
        assert watched["status"] == "completed"
        assert watched["enabled"] is True

        assert tools.get_evaluation_status("kb", outcome.run_id)["run_id"] == outcome.run_id
    finally:
        tools.state.close()


def test_the_cli_status_line_survives_a_run_it_did_not_start(
    seeded: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    from pheasant.cli import _print_evaluation_status

    evaluation_store.open_run(
        seeded.state,
        run_id="run-elsewhere",
        kb_id="kb",
        snapshot_id="kb-x",
        started_at="2026-01-01T00:00:00Z",
        mode="current_state",
        config_digest="c",
        owner="other-container:7",
        total_units=36,
    )
    evaluation_store.heartbeat_run(
        seeded.state,
        run_id="run-elsewhere",
        now="2026-01-01T00:00:05Z",
        phase="replay",
        detail="anchor/B2",
        completed_units=9,
    )
    _print_evaluation_status(evaluation.progress(seeded.state, "kb"))
    printed = capsys.readouterr().out
    assert "running" in printed
    assert "25%" in printed
    assert "anchor/B2" in printed
    assert "other-container:7" in printed


def test_the_status_surface_says_nothing_has_run_rather_than_guessing(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    try:
        payload = evaluation.progress(engine.state, "kb")
        assert payload["status"] == "none"
        assert "no evaluation batch" in payload["detail"].lower()
    finally:
        engine.close()


def test_an_unknown_run_id_is_reported_as_unknown(seeded: Any) -> None:
    payload = evaluation.progress(seeded.state, "kb", "run-does-not-exist")
    assert payload == {"run_id": "run-does-not-exist", "status": "unknown"}


def test_evidence_recorded_before_a_crash_survives_it(
    seeded: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = seeded.state.rows("SELECT COUNT(*) AS c FROM evaluation_proofs")[0]["c"]
    evaluation.record_evidence(
        seeded.state,
        seeded.config,
        query="a question asked during the run",
        target_id=_artifact(seeded, "runbook"),
        event_type="selected",
        interaction_id="mid-run",
    )
    _interrupt_after(monkeypatch, replays=1)
    with pytest.raises(Killed):
        evaluation.run(seeded)
    after = seeded.state.rows("SELECT COUNT(*) AS c FROM evaluation_proofs")[0]["c"]
    assert after == before + 1


REPO_ROOT = Path(__file__).resolve().parents[1]
CI_DIR = REPO_ROOT / "deploy" / "compose" / "ci"


def test_every_ci_compose_config_is_valid_for_the_role_it_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import yaml

    from pheasant.config.schema import PheasantConfig
    from pheasant.deployment.roles import resolve_role, validate_role

    topologies = sorted(CI_DIR.glob("docker-compose.*.yml"))
    assert topologies, "no CI compose topologies found"

    checked = 0
    for topology in topologies:
        compose = yaml.safe_load(topology.read_text(encoding="utf-8"))
        for name, service in (compose.get("services") or {}).items():
            command = service.get("command") or []
            if not (isinstance(command, list) and "--role" in command):
                continue
            role = command[command.index("--role") + 1]
            mounted = [
                str(volume).split(":", 1)[0]
                for volume in (service.get("volumes") or [])
                if isinstance(volume, str) and ":/config/pheasant.yaml" in str(volume)
            ]
            assert mounted, f"{topology.name}:{name} runs --role {role} with no config mounted"
            config_path = (CI_DIR / mounted[0]).resolve()
            assert config_path.exists(), f"{topology.name}:{name} mounts a missing {config_path}"

            config = PheasantConfig.model_validate(
                yaml.safe_load(config_path.read_text(encoding="utf-8"))
            )
            with monkeypatch.context() as patched:
                for key, value in (service.get("environment") or {}).items():
                    patched.setenv(str(key), str(value))
                validate_role(resolve_role(config, role), config)
            checked += 1

    assert checked >= 2, f"expected several roled services across the topologies, saw {checked}"


def test_the_ci_evaluation_config_is_valid_for_the_role_that_uses_it() -> None:
    import yaml

    from pheasant.config.schema import PheasantConfig

    config = PheasantConfig.model_validate(
        yaml.safe_load((CI_DIR / "pheasant.evaluation.yaml").read_text(encoding="utf-8"))
    )
    assert config.evaluation.enabled is True
    assert config.evaluation.on_material_snapshot is False
    assert config.sync.scheduler.enabled is False
    assert 5 <= config.evaluation.run_stale_seconds <= 60
    assert config.evaluation.promotion.enabled is False


def test_the_smoke_script_waits_out_the_window_it_configures() -> None:
    import yaml

    from pheasant.config.schema import PheasantConfig

    config = PheasantConfig.model_validate(
        yaml.safe_load((CI_DIR / "pheasant.evaluation.yaml").read_text(encoding="utf-8"))
    )
    script = (CI_DIR / "evaluation-smoke.sh").read_text(encoding="utf-8")
    waits = [int(match) for match in re.findall(r"^sleep (\d+)$", script, re.MULTILINE)]
    assert waits, "the smoke script never waits out the heartbeat window"
    assert max(waits) > config.evaluation.run_stale_seconds, (
        f"the script's longest wait ({max(waits)}s) does not exceed the configured "
        f"run_stale_seconds ({config.evaluation.run_stale_seconds}s), so nothing will "
        "ever be reclaimable when it checks"
    )


def test_the_container_runner_asserts_what_the_smoke_script_parses() -> None:
    runner = (CI_DIR / "scripts" / "run_evaluation.py").read_text(encoding="utf-8")
    script = (CI_DIR / "evaluation-smoke.sh").read_text(encoding="utf-8")
    for field in ("run_id", "status", "attempts", "resumed_replays", "gates_passed"):
        assert f'"{field}"' in runner, f"the runner no longer prints {field}"
    for field in ("status", "attempts", "resumed_replays"):
        assert f'outcome["{field}"]' in script, f"the script no longer asserts on {field}"


RUN_STALE = 20.0


def _seconds_ago(seconds: float) -> str:
    from datetime import timedelta

    from pheasant.evaluation.contracts import UTC, datetime

    return (
        (datetime.now(UTC) - timedelta(seconds=seconds))
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def _abandoned_lease(state: Any, *, heartbeat_at: str, owner: str = "dead-host:1") -> None:
    state.conn.execute(
        "INSERT INTO source_leases(source_id, owner, acquired_at, heartbeat_at) "
        "VALUES(?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
        "owner=excluded.owner, acquired_at=excluded.acquired_at, "
        "heartbeat_at=excluded.heartbeat_at",
        (EVALUATION_LEASE, owner, heartbeat_at, heartbeat_at),
    )
    state.conn.commit()


def _lease_owner(state: Any) -> str | None:
    rows = state.rows("SELECT owner FROM source_leases WHERE source_id=?", (EVALUATION_LEASE,))
    return str(rows[0]["owner"]) if rows else None


def _kill_a_batch(state: Any, *, ago: float, run_id: str = "run-killed") -> None:
    stopped = _seconds_ago(ago)
    evaluation_store.open_run(
        state,
        run_id=run_id,
        kb_id="kb",
        snapshot_id="kb-x",
        started_at=_seconds_ago(ago + 30),
        mode="current_state",
        config_digest="c",
        owner="dead-host:1",
        total_units=36,
    )
    evaluation_store.heartbeat_run(
        state,
        run_id=run_id,
        now=stopped,
        phase="replay",
        detail="anchor/B3",
        completed_units=7,
    )
    _abandoned_lease(state, heartbeat_at=stopped)


def test_reclaiming_a_run_frees_the_lease_its_killed_process_never_released(
    seeded: Any,
) -> None:
    _kill_a_batch(seeded.state, ago=25.0)

    reclaimed = reclaim_interrupted_runs(seeded.state, "kb", stale_after_seconds=RUN_STALE)
    assert reclaimed == ["run-killed"]
    assert evaluation_store.run_status(seeded.state, "run-killed")["status"] == "interrupted"
    assert _lease_owner(seeded.state) is None, (
        "the run was advertised as resumable while its lease still said someone was running it"
    )


def test_the_resume_a_reclaim_advertises_actually_runs(seeded: Any) -> None:
    _kill_a_batch(seeded.state, ago=25.0)
    reclaim_interrupted_runs(seeded.state, "kb", stale_after_seconds=RUN_STALE)

    outcome = evaluation.run(seeded)
    assert outcome.status == "completed", outcome.skipped_reason
    assert outcome.skipped_reason == ""


def test_a_lease_that_is_still_beating_survives_a_reclaim(seeded: Any) -> None:
    from pheasant.evaluation.contracts import utc_now

    _kill_a_batch(seeded.state, ago=25.0)
    _abandoned_lease(seeded.state, heartbeat_at=utc_now(), owner="successor:2")

    reclaimed = reclaim_interrupted_runs(seeded.state, "kb", stale_after_seconds=RUN_STALE)
    assert reclaimed == ["run-killed"]
    assert _lease_owner(seeded.state) == "successor:2"


def test_a_held_lease_still_makes_a_second_run_decline(seeded: Any) -> None:
    from pheasant.evaluation.contracts import utc_now

    _abandoned_lease(seeded.state, heartbeat_at=utc_now(), owner="other-replica:9")
    outcome = evaluation.run(seeded)
    assert outcome.status == "skipped"
    assert "lease" in outcome.skipped_reason
    assert _lease_owner(seeded.state) == "other-replica:9"


def test_a_skipped_run_never_reports_that_its_gates_passed(seeded: Any) -> None:
    from pheasant.evaluation.contracts import utc_now

    _abandoned_lease(seeded.state, heartbeat_at=utc_now(), owner="other-replica:9")
    held = evaluation.run(seeded)
    assert held.status == "skipped"
    assert held.gates == []
    assert held.gates_passed is False

    seeded.config.evaluation.enabled = False
    disabled = evaluation.run(seeded)
    assert disabled.status == "skipped"
    assert disabled.gates_passed is False


def test_a_completed_run_still_reports_its_gates(seeded: Any) -> None:
    outcome = evaluation.run(seeded)
    assert outcome.status == "completed"
    assert outcome.gates, "a completed run published no gates at all"
    assert outcome.gates_passed is all(gate.passed for gate in outcome.gates)
