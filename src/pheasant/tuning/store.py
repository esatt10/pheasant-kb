from __future__ import annotations

import json
import logging
import os
import uuid
from pathlib import Path
from typing import Any

from pheasant.evaluation.contracts import utc_now
from pheasant.tuning.contracts import (
    Decision,
    Diagnosis,
    Experiment,
    Trial,
    TuningBundle,
)

logger = logging.getLogger(__name__)

COLD_SUBDIR = "tuning"

RUNNING = "running"
COMPLETED = "completed"
FAILED = "failed"
INTERRUPTED = "interrupted"
CANCELLED = "cancelled"


def _json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _write(state: Any, sql: str, params: tuple[Any, ...] = ()) -> int:
    _rows, rowcount = state.backend.statement(sql, params)
    state.backend.commit()
    return int(rowcount or 0)


def cold_dir(exports_path: str | Path, kb_id: str, experiment_id: str) -> Path:
    return Path(exports_path) / COLD_SUBDIR / kb_id / experiment_id


def write_cold(
    exports_path: str | Path | None,
    kb_id: str,
    experiment_id: str,
    name: str,
    records: list[dict[str, Any]],
) -> str:
    if not exports_path or not records:
        return ""
    tmp: Path | None = None
    try:
        import zstandard

        target = cold_dir(exports_path, kb_id, experiment_id)
        target.mkdir(parents=True, exist_ok=True)
        path = target / f"{name}.jsonl.zst"
        tmp = path.with_suffix(f".{uuid.uuid4().hex}.partial")
        body = "\n".join(_json(record) for record in records).encode("utf-8")
        compressor = zstandard.ZstdCompressor(level=10)
        tmp.write_bytes(compressor.compress(body))
        os.replace(tmp, path)
        return str(path)
    except Exception:  # noqa: BLE001 - cold storage must never fail a batch
        logger.warning(
            "tuning: could not write cold payload %r for %s", name, experiment_id, exc_info=True
        )
        try:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        return ""


def read_cold(ref: str) -> list[dict[str, Any]]:
    if not ref:
        return []
    try:
        import zstandard

        raw = zstandard.ZstdDecompressor().decompress(Path(ref).read_bytes())
        return [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    except Exception:  # noqa: BLE001
        logger.warning("tuning: could not read cold payload %r", ref, exc_info=True)
        return []


def open_experiment(
    state: Any,
    experiment: Experiment,
    *,
    owner: str,
    stale_before: str | None = None,
) -> bool:
    now = utc_now()
    existing = state.rows(
        "SELECT experiment_id, status, heartbeat_at, attempts FROM tuning_experiments "
        "WHERE experiment_id = ?",
        (experiment.experiment_id,),
    )
    if not existing:
        _write(
            state,
            """INSERT INTO tuning_experiments
               (experiment_id, kb_id, snapshot_id, cohort_id, holdout_cohort_id,
                control_cohort_id, space_digest, baseline_point_id, budget_json,
                started_at, status, phase, owner, attempts)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1)
               ON CONFLICT (experiment_id) DO NOTHING""",
            (
                experiment.experiment_id,
                experiment.kb_id,
                experiment.snapshot_id,
                experiment.cohort_id,
                experiment.holdout_cohort_id,
                experiment.control_cohort_id,
                experiment.space_digest,
                experiment.baseline_point.point_id,
                _json(experiment.budget),
                now,
                RUNNING,
                "starting",
                owner,
            ),
        )
        rows = state.rows(
            "SELECT owner FROM tuning_experiments WHERE experiment_id = ?",
            (experiment.experiment_id,),
        )
        return bool(rows) and str(rows[0]["owner"]) == owner

    row = existing[0]
    if str(row["status"]) == RUNNING:
        heartbeat = str(row["heartbeat_at"] or "")
        if not stale_before or (heartbeat and heartbeat > stale_before):
            return False
    changed = _write(
        state,
        """UPDATE tuning_experiments
              SET status = ?, owner = ?, started_at = ?, finished_at = NULL,
                  error = NULL, heartbeat_at = ?, attempts = attempts + 1,
                  phase = 'starting'
            WHERE experiment_id = ? AND status <> ?""",
        (RUNNING, owner, now, now, experiment.experiment_id, RUNNING),
    )
    if changed:
        return True
    changed = _write(
        state,
        """UPDATE tuning_experiments
              SET owner = ?, started_at = ?, heartbeat_at = ?, attempts = attempts + 1,
                  phase = 'starting'
            WHERE experiment_id = ? AND status = ? AND COALESCE(heartbeat_at, '') <= ?""",
        (owner, now, now, experiment.experiment_id, RUNNING, stale_before or ""),
    )
    return bool(changed)


def publish_phase(
    state: Any,
    experiment_id: str,
    *,
    phase: str,
    detail: str = "",
    completed: int | None = None,
    total: int | None = None,
    searches: int | None = None,
) -> None:
    sets = ["phase = ?", "phase_detail = ?", "heartbeat_at = ?"]
    params: list[Any] = [phase, detail, utc_now()]
    if completed is not None:
        sets.append("completed_units = ?")
        params.append(int(completed))
    if total is not None:
        sets.append("total_units = ?")
        params.append(int(total))
    if searches is not None:
        sets.append("searches = ?")
        params.append(int(searches))
    params.append(experiment_id)
    _write(
        state,
        f"UPDATE tuning_experiments SET {', '.join(sets)} WHERE experiment_id = ?",
        tuple(params),
    )


def request_cancel(state: Any, kb_id: str, experiment_id: str, *, requested_by: str) -> bool:
    changed = _write(
        state,
        """UPDATE tuning_experiments SET cancel_requested = 1, cancel_requested_by = ?
            WHERE experiment_id = ? AND kb_id = ? AND status = ?""",
        (requested_by, experiment_id, kb_id, RUNNING),
    )
    return bool(changed)


def cancel_requested(state: Any, experiment_id: str) -> str:
    try:
        rows = state.rows(
            "SELECT cancel_requested, cancel_requested_by FROM tuning_experiments "
            "WHERE experiment_id = ?",
            (experiment_id,),
        )
    except Exception:  # noqa: BLE001 - a /state predating the column
        return ""
    if not rows or not int(rows[0]["cancel_requested"] or 0):
        return ""
    return str(rows[0]["cancel_requested_by"] or "a caller")


def prune_experiment(
    state: Any, kb_id: str, experiment_id: str, *, exports_path: str | Path | None = None
) -> dict[str, int]:
    with state.conn:
        deleted = state.conn.execute(
            "DELETE FROM tuning_experiments WHERE experiment_id=? AND kb_id=? AND status<>? "
            "RETURNING experiment_id",
            (experiment_id, kb_id, RUNNING),
        ).fetchall()
        if not deleted:
            return {"experiments": 0, "trials": 0, "decisions": 0}
        experiments = len(deleted)
        trials = len(
            state.conn.execute(
                "DELETE FROM tuning_trials WHERE experiment_id=? RETURNING trial_id",
                (experiment_id,),
            ).fetchall()
        )
        decisions = len(
            state.conn.execute(
                "DELETE FROM tuning_decisions WHERE experiment_id=? AND kb_id=? "
                "RETURNING decision_id",
                (experiment_id, kb_id),
            ).fetchall()
        )
        if exports_path:
            import shutil

            root = (Path(exports_path) / COLD_SUBDIR).resolve()
            target = cold_dir(exports_path, kb_id, experiment_id).resolve()
            if target.is_relative_to(root) and target != root and target.is_dir():
                shutil.rmtree(target)
    return {"experiments": experiments, "trials": trials, "decisions": decisions}


def heartbeat(state: Any, experiment_id: str) -> None:
    _write(
        state,
        "UPDATE tuning_experiments SET heartbeat_at = ? WHERE experiment_id = ? AND status = ?",
        (utc_now(), experiment_id, RUNNING),
    )


def close_experiment(
    state: Any,
    experiment_id: str,
    *,
    status: str,
    report: dict[str, Any] | None = None,
    diagnosis: Diagnosis | None = None,
    error: str = "",
) -> None:
    _write(
        state,
        """UPDATE tuning_experiments
              SET status = ?, finished_at = ?, phase = ?, report_json = ?,
                  diagnosis_json = COALESCE(?, diagnosis_json), error = ?
            WHERE experiment_id = ?""",
        (
            status,
            utc_now(),
            status,
            _json(report) if report is not None else None,
            _json(diagnosis.as_dict()) if diagnosis is not None else None,
            error,
            experiment_id,
        ),
    )


def reclaim_stale_experiments(state: Any, kb_id: str, stale_before: str) -> list[str]:
    rows = state.rows(
        """SELECT experiment_id FROM tuning_experiments
            WHERE kb_id = ? AND status = ? AND COALESCE(heartbeat_at, '') <= ?""",
        (kb_id, RUNNING, stale_before),
    )
    reclaimed: list[str] = []
    for row in rows:
        experiment_id = str(row["experiment_id"])
        changed = _write(
            state,
            """UPDATE tuning_experiments
                  SET status = ?, finished_at = ?, phase = ?,
                      error = 'the process running this batch stopped'
                WHERE experiment_id = ? AND status = ? AND COALESCE(heartbeat_at, '') <= ?""",
            (INTERRUPTED, utc_now(), INTERRUPTED, experiment_id, RUNNING, stale_before),
        )
        if changed:
            reclaimed.append(experiment_id)
    return reclaimed


def experiment_status(state: Any, experiment_id: str) -> dict[str, Any] | None:
    rows = state.rows("SELECT * FROM tuning_experiments WHERE experiment_id = ?", (experiment_id,))
    return _experiment_row(rows[0]) if rows else None


def active_experiment(state: Any, kb_id: str) -> dict[str, Any] | None:
    rows = state.rows(
        """SELECT * FROM tuning_experiments WHERE kb_id = ? AND status = ?
            ORDER BY started_at DESC""",
        (kb_id, RUNNING),
    )
    return _experiment_row(rows[0]) if rows else None


def latest_experiment(state: Any, kb_id: str) -> dict[str, Any] | None:
    rows = state.rows(
        "SELECT * FROM tuning_experiments WHERE kb_id = ? ORDER BY started_at DESC",
        (kb_id,),
    )
    return _experiment_row(rows[0]) if rows else None


def list_experiments(state: Any, kb_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
    rows = state.rows(
        "SELECT * FROM tuning_experiments WHERE kb_id = ? ORDER BY started_at DESC LIMIT ?",
        (kb_id, int(limit)),
    )
    return [_experiment_row(row) for row in rows]


def _experiment_row(row: Any) -> dict[str, Any]:
    def value(key: str, default: Any = None) -> Any:
        try:
            return row[key]
        except (KeyError, IndexError, TypeError):
            return default

    completed = int(value("completed_units", 0) or 0)
    total = int(value("total_units", 0) or 0)
    return {
        "experiment_id": str(value("experiment_id", "")),
        "kb_id": str(value("kb_id", "")),
        "snapshot_id": str(value("snapshot_id", "")),
        "cohort_id": str(value("cohort_id", "")),
        "status": str(value("status", "")),
        "phase": str(value("phase") or ""),
        "phase_detail": str(value("phase_detail") or ""),
        "completed_units": completed,
        "total_units": total,
        "progress": (completed / total) if total else None,
        "searches": int(value("searches", 0) or 0),
        "started_at": str(value("started_at") or ""),
        "finished_at": str(value("finished_at") or ""),
        "heartbeat_at": str(value("heartbeat_at") or ""),
        "attempts": int(value("attempts", 0) or 0),
        "error": str(value("error") or ""),
        "diagnosis": json.loads(value("diagnosis_json") or "null"),
        "report": json.loads(value("report_json") or "null"),
    }


def save_trial(state: Any, trial: Trial, kb_id: str, *, cold_ref: str = "") -> list[str]:
    problems = trial.validate()
    if problems:
        logger.warning("tuning: refusing to store trial %s: %s", trial.trial_id, problems)
        return problems
    _write(
        state,
        """INSERT INTO tuning_trials
           (trial_id, experiment_id, kb_id, point_id, cohort_id, cohort_name,
            cost_class, motivating_stage, generation, created_at,
            evaluated_queries, excluded_queries, searches, duration_ms,
            primary_metric, point_json, proposal_json, metrics_json,
            histogram_json, cold_ref, failed)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT (trial_id) DO NOTHING""",
        (
            trial.trial_id,
            trial.experiment_id,
            kb_id,
            trial.proposal.point.point_id,
            trial.cohort_id,
            trial.cohort_name,
            trial.proposal.cost_class,
            trial.proposal.motivating_stage,
            trial.proposal.generation,
            trial.created_at,
            trial.evaluated_queries,
            trial.excluded_queries,
            trial.searches,
            trial.duration_ms,
            trial.metrics.get(PRIMARY_METRIC),
            _json(trial.proposal.point.as_dict()),
            _json(trial.proposal.as_dict()),
            _json(trial.metrics),
            _json(trial.histogram),
            cold_ref,
            trial.failed,
        ),
    )
    return []


PRIMARY_METRIC = "known_positive_reciprocal_rank"


def load_trials(state: Any, experiment_id: str) -> dict[str, dict[str, Any]]:
    rows = state.rows(
        "SELECT * FROM tuning_trials WHERE experiment_id = ?",
        (experiment_id,),
    )
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = f"{row['point_id']}::{row['cohort_id']}"
        out[key] = {
            "trial_id": str(row["trial_id"]),
            "point_id": str(row["point_id"]),
            "cohort_id": str(row["cohort_id"]),
            "cohort_name": str(row["cohort_name"]),
            "cost_class": str(row["cost_class"]),
            "motivating_stage": str(row["motivating_stage"]),
            "generation": int(row["generation"] or 0),
            "metrics": json.loads(row["metrics_json"] or "{}"),
            "histogram": json.loads(row["histogram_json"] or "{}"),
            "proposal": json.loads(row["proposal_json"] or "{}"),
            "point": json.loads(row["point_json"] or "{}"),
            "evaluated_queries": int(row["evaluated_queries"] or 0),
            "excluded_queries": int(row["excluded_queries"] or 0),
            "searches": int(row["searches"] or 0),
            "duration_ms": float(row["duration_ms"] or 0.0),
            "cold_ref": str(row["cold_ref"] or ""),
            "failed": str(row["failed"] or ""),
        }
    return out


def save_decision(state: Any, decision: Decision, kb_id: str) -> None:
    _write(
        state,
        """INSERT INTO tuning_decisions
           (decision_id, experiment_id, kb_id, outcome, reason, winning_point_id,
            gates_passed, holdout_confirmed, control_regressed, created_at, payload_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT (decision_id) DO NOTHING""",
        (
            decision.decision_id,
            decision.experiment_id,
            kb_id,
            decision.outcome,
            decision.reason,
            decision.winning_point_id,
            1 if decision.gates_passed else 0,
            1 if decision.holdout_confirmed else 0,
            1 if decision.control_regressed else 0,
            decision.created_at,
            _json(decision.as_dict()),
        ),
    )


def save_bundle(state: Any, bundle: TuningBundle) -> None:
    _write(
        state,
        """INSERT INTO tuning_bundles
           (bundle_id, kb_id, experiment_id, decision_id, snapshot_id, created_at,
            parameters_json, replaces_json, payload_json)
           VALUES (?,?,?,?,?,?,?,?,?)
           ON CONFLICT (kb_id, bundle_id) DO NOTHING""",
        (
            bundle.bundle_id,
            bundle.kb_id,
            bundle.experiment_id,
            bundle.decision_id,
            bundle.snapshot_id,
            bundle.created_at,
            _json(bundle.parameters),
            _json(bundle.replaces),
            _json(bundle.as_dict()),
        ),
    )


def apply_bundle(state: Any, kb_id: str, bundle_id: str, *, applied_by: str) -> dict[str, Any]:
    rows = state.rows(
        "SELECT payload_json, parameters_json FROM tuning_bundles "
        "WHERE kb_id = ? AND bundle_id = ?",
        (kb_id, bundle_id),
    )
    if not rows:
        raise KeyError(f"Unknown tuning bundle for {kb_id}: {bundle_id}")
    now = utc_now()
    payload = json.loads(rows[0]["payload_json"])
    payload.update(applied_at=now, applied_by=applied_by)
    from pheasant.artifacts.publications import publish

    with state.conn:
        state.conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext(?))", ("pheasant:tuning:" + kb_id,)
        )
        previous = active_overlay(state, kb_id)
        state.conn.execute(
            "UPDATE tuning_bundles SET superseded_at=? "
            "WHERE kb_id=? AND applied_at IS NOT NULL AND superseded_at IS NULL",
            (now, kb_id),
        )
        state.conn.execute(
            "UPDATE tuning_bundles SET applied_at=?,applied_by=?,superseded_at=NULL,"
            "replaces_json=? "
            "WHERE kb_id=? AND bundle_id=?",
            (now, applied_by, _json((previous or {}).get("parameters") or {}), kb_id, bundle_id),
        )
        publish(
            state,
            kb_id,
            f"tuning:{bundle_id}",
            payload,
            receipt={
                "experiment_id": payload.get("experiment_id"),
                "decision_id": payload.get("decision_id"),
                "retrieval_eligible": False,
            },
            transaction=False,
        )
    return payload


def revert_bundle(
    state: Any, kb_id: str, *, applied_by: str, to: str = "base"
) -> dict[str, Any] | None:
    active = active_overlay(state, kb_id)
    if not active:
        return None
    now = utc_now()
    _write(
        state,
        """UPDATE tuning_bundles SET superseded_at = ?, applied_by = ?
            WHERE kb_id = ? AND bundle_id = ? AND superseded_at IS NULL""",
        (now, applied_by, kb_id, active["bundle_id"]),
    )
    if to and to != "base":
        apply_bundle(state, kb_id, to, applied_by=f"{applied_by} (rollback)")
    return active


def lineage(state: Any, kb_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
    rows = state.rows(
        """SELECT bundle_id, experiment_id, decision_id, created_at, applied_at,
                  applied_by, superseded_at, parameters_json, replaces_json
             FROM tuning_bundles
            WHERE kb_id = ? AND applied_at IS NOT NULL
            ORDER BY applied_at DESC,
                     CASE WHEN superseded_at IS NULL THEN 0 ELSE 1 END,
                     superseded_at DESC
            LIMIT ?""",
        (kb_id, int(limit)),
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        out.append(
            {
                "bundle_id": str(row["bundle_id"]),
                "experiment_id": str(row["experiment_id"] or ""),
                "decision_id": str(row["decision_id"] or ""),
                "created_at": str(row["created_at"] or ""),
                "applied_at": str(row["applied_at"] or ""),
                "applied_by": str(row["applied_by"] or ""),
                "superseded_at": str(row["superseded_at"] or ""),
                "active": not row["superseded_at"],
                "parameters": json.loads(row["parameters_json"] or "{}"),
                "replaced": json.loads(row["replaces_json"] or "{}"),
            }
        )
    return out


def active_overlay(state: Any, kb_id: str) -> dict[str, Any] | None:
    rows = state.rows(
        """SELECT bundle_id, parameters_json, applied_at, applied_by, experiment_id,
                  decision_id, replaces_json
             FROM tuning_bundles
            WHERE kb_id = ? AND applied_at IS NOT NULL AND superseded_at IS NULL
            ORDER BY applied_at DESC""",
        (kb_id,),
    )
    if not rows:
        return None
    row = rows[0]
    return {
        "bundle_id": str(row["bundle_id"]),
        "parameters": json.loads(row["parameters_json"] or "{}"),
        "replaces": json.loads(row["replaces_json"] or "{}"),
        "applied_at": str(row["applied_at"] or ""),
        "applied_by": str(row["applied_by"] or ""),
        "experiment_id": str(row["experiment_id"] or ""),
        "decision_id": str(row["decision_id"] or ""),
    }


def load_bundle_row(state: Any, kb_id: str, bundle_id: str) -> dict[str, Any] | None:
    rows = state.rows(
        "SELECT payload_json FROM tuning_bundles WHERE kb_id = ? AND bundle_id = ?",
        (kb_id, bundle_id),
    )
    return json.loads(rows[0]["payload_json"]) if rows else None


def list_bundles(state: Any, kb_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
    rows = state.rows(
        "SELECT * FROM tuning_bundles WHERE kb_id = ? ORDER BY created_at DESC LIMIT ?",
        (kb_id, int(limit)),
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        payload = json.loads(row["payload_json"] or "{}")
        payload["applied_at"] = str(row["applied_at"] or "")
        payload["applied_by"] = str(row["applied_by"] or "")
        payload["superseded_at"] = str(row["superseded_at"] or "")
        payload["active"] = bool(row["applied_at"] and not row["superseded_at"])
        out.append(payload)
    return out
