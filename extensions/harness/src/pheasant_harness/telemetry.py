"""What the harness tells an operator, and every place it tells it.

Three signals, each from the durable record rather than from a process, so an
operator sees the same thing whichever replica answers and after a restart:

* **The overview** (:func:`overview`): runs by state and workload, how long
  they took, what they spent against their budgets, what the verifier decided,
  what was delivered where, every connection call by provider and outcome, the
  approvals waiting, and the effects nobody can confirm. Computed from the
  harness tables over a window; this is what the Admin page's Harness tab
  renders, and what ``get_harness_telemetry`` / ``GET /harness/telemetry``
  return.
* **One trace per finished run** (:func:`run_spans`, :func:`emit_pending`):
  ``pheasant.harness.run`` with a child span per phase the run went through,
  per step attempt, per connection call, per effect and per verification,
  rebuilt from the journal once the run is terminal. Emitted exactly as sync
  traces are (`pheasant.telemetry.sync_trace.emit`): one ``otel.span`` JSON
  line each on stdout -- which Container Apps ships to Log Analytics -- and
  over OTLP when a collector is configured. The ids are derived from the run
  id, so the trace a collector holds and the one this page names are one
  trace. A run is claimed in ``harness_telemetry_traces`` before it is
  emitted, so two replicas emit it once. Spans carry the workload, state,
  usage and the models' spend, never the person who asked.
* **Prometheus** (``/metrics``): ``pheasant_harness_*`` counters for runs,
  steps, connection calls and verifications as their traces are emitted, and
  gauges for what is live now.

Where each signal goes is listed by :func:`destinations` -- configured or not
-- and :func:`test_destination` sends one test span to a destination and says
what happened, so an export path can be proven before anything depends on it.
With no collector configured (the standalone default, and any region not yet
connected to a cloud) the OTLP and Azure Monitor rows say so and their test
reports ``not_configured``; the stdout and Prometheus paths are always on.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import socket
import time
from datetime import UTC, datetime
from typing import Any

from pheasant_harness.common import loads, now

logger = logging.getLogger(__name__)

SPAN_PREFIX = "pheasant.harness"
TERMINAL = ("succeeded", "partial", "failed", "cancelled")
LIVE = ("accepted", "running", "verifying", "delivering", "reconciling", "waiting")
_PHASES = {
    "run.accepted": "accepted",
    "run.running": "running",
    "run.resumed": "running",
    "run.waiting": "waiting",
    "run.verifying": "verifying",
    "run.delivering": "delivering",
    "run.reconciling": "reconciling",
}
_METRICS = {
    "pheasant_harness_runs_total": ("counter", "Harness runs finished", ("workload", "state")),
    "pheasant_harness_run_seconds": ("histogram", "Harness run wall time", ("workload",)),
    "pheasant_harness_steps_total": (
        "counter",
        "Harness step attempts finished",
        ("action", "status"),
    ),
    "pheasant_harness_connection_calls_total": (
        "counter",
        "Requests the harness made through connected accounts",
        ("provider", "action", "outcome"),
    ),
    "pheasant_harness_verifications_total": (
        "counter",
        "Checks the verifier ran",
        ("outcome",),
    ),
    "pheasant_harness_traces_emitted_total": (
        "counter",
        "Run traces written to stdout and offered to the OTLP exporter",
        ("exported",),
    ),
    "pheasant_harness_runs_live": ("gauge", "Harness runs not yet finished", ("state",)),
    "pheasant_harness_approvals_pending": ("gauge", "Writes waiting for an approval", ()),
    "pheasant_harness_effects_uncertain": (
        "gauge",
        "Effects that may have reached their target and cannot be confirmed",
        (),
    ),
}
_REGISTERED = False


# -- metrics -------------------------------------------------------------------------


def ensure_metrics() -> None:
    global _REGISTERED
    if _REGISTERED:
        return
    from pheasant.telemetry.metrics import REGISTRY

    for name, (kind, help_text, labels) in _METRICS.items():
        try:
            if kind == "histogram":
                REGISTRY.histogram(name, help_text, labels)
            else:
                getattr(REGISTRY, kind)(name, help_text, labels)
        except (ValueError, KeyError):  # already registered by an earlier import
            pass
    _REGISTERED = True


def _metric(method: str, name: str, value: float = 1.0, **labels: str) -> None:
    try:
        from pheasant.telemetry.metrics import REGISTRY

        ensure_metrics()
        getattr(REGISTRY, method)(name, value, **labels)
    except Exception:  # noqa: BLE001 - a metric is never load-bearing
        logger.debug("harness metric %s failed", name, exc_info=True)


def metric_values() -> dict[str, list[dict]]:
    """The ``pheasant_harness_*`` series as ``/metrics`` renders them, parsed."""
    from pheasant.telemetry.metrics import REGISTRY

    ensure_metrics()
    found: dict[str, list[dict]] = {name: [] for name in _METRICS}
    for line in REGISTRY.render().splitlines():
        if not line.startswith("pheasant_harness_") or line.startswith("#"):
            continue
        series, _, value = line.rpartition(" ")
        name, _, labels = series.partition("{")
        base = next((m for m in _METRICS if name == m or name.startswith(m + "_")), None)
        if base is None:
            continue
        found[base].append({"series": series, "value": float(value)})
    return found


def publish_gauges(harness: Any) -> None:
    states = {
        row["state"]: int(row["n"])
        for row in harness.state.rows(
            "SELECT state, COUNT(*) AS n FROM harness_runs WHERE kb_id=? GROUP BY state",
            (harness.kb_id,),
        )
    }
    for state in LIVE:
        _metric("set", "pheasant_harness_runs_live", float(states.get(state, 0)), state=state)
    _metric("set", "pheasant_harness_approvals_pending", float(_count_waiting_approvals(harness)))
    _metric("set", "pheasant_harness_effects_uncertain", float(_count_uncertain(harness)))


def _count_waiting_approvals(harness: Any) -> int:
    rows = harness.state.rows(
        "SELECT wait_json FROM harness_runs WHERE kb_id=? AND state='waiting'", (harness.kb_id,)
    )
    return sum(1 for row in rows if (loads(row["wait_json"], {}) or {}).get("kind") == "approval")


def _count_uncertain(harness: Any) -> int:
    rows = harness.state.rows(
        "SELECT COUNT(*) AS n FROM harness_effects e JOIN harness_runs r ON r.id=e.run_id "
        "WHERE r.kb_id=? AND e.state='uncertain'",
        (harness.kb_id,),
    )
    return int(rows[0]["n"]) if rows else 0


# -- traces --------------------------------------------------------------------------


def trace_id(run_id: str) -> str:
    return hashlib.sha256(f"harness-trace\0{run_id}".encode()).hexdigest()[:32]


def _span_id(trace: str, name: str) -> str:
    return hashlib.sha256(f"{trace}\0{name}".encode()).hexdigest()[:16]


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(float(epoch), UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _span(
    trace: str,
    key: str,
    name: str,
    parent: str | None,
    start: float,
    end: float,
    ok: bool,
    attributes: dict,
    message: str | None = None,
) -> dict:
    from pheasant.telemetry.sync_trace import SPAN_TYPE

    end = max(float(end), float(start))
    return {
        "type": SPAN_TYPE,
        "name": name,
        "kind": "INTERNAL",
        "trace_id": trace,
        "span_id": _span_id(trace, key),
        "parent_span_id": parent,
        "start_time": _iso(start),
        "end_time": _iso(end),
        "duration_ms": round((end - float(start)) * 1000, 1),
        "status": {"code": "OK" if ok else "ERROR", **({"message": message} if message else {})},
        "resource": {
            "service.name": "pheasant",
            "service.instance.id": socket.gethostname(),
            **(
                {"pheasant.role": os.environ["PHEASANT_ROLE"]}
                if os.environ.get("PHEASANT_ROLE")
                else {}
            ),
        },
        "attributes": {k: v for k, v in attributes.items() if v is not None},
    }


def spent_by_run(harness: Any, run_ids: list[str]) -> dict[str, dict[str, float]]:
    """What each run spent, summed over its step attempts (where spend is recorded)."""
    found: dict[str, dict[str, float]] = {}
    for start in range(0, len(run_ids), 500):
        chunk = run_ids[start : start + 500]
        if not chunk:
            continue
        marks = ",".join("?" for _ in chunk)
        for row in harness.state.rows(
            f"SELECT run_id, spent_json FROM harness_attempts WHERE run_id IN ({marks})",
            tuple(chunk),
        ):
            totals = found.setdefault(row["run_id"], {})
            for key, value in (loads(row["spent_json"], {}) or {}).items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    totals[key] = totals.get(key, 0) + value
    return found


def run_spans(harness: Any, run: dict) -> list[dict]:
    """The run's trace, rebuilt from its journal: a root and one child per thing it did."""
    trace = trace_id(run["id"])
    usage = {**(run.get("usage") or {}), **spent_by_run(harness, [run["id"]]).get(run["id"], {})}
    cost = run_costs(harness, [run["id"]]).get(run["id"], {}).get("run")
    result = run.get("result") or {}
    root_key = "run"
    root_id = _span_id(trace, root_key)
    start, end = float(run["created_at"]), float(run["updated_at"])
    spans = [
        _span(
            trace,
            root_key,
            f"{SPAN_PREFIX}.run",
            None,
            start,
            end,
            run["state"] == "succeeded",
            {
                "pheasant.harness.run_id": run["id"],
                "pheasant.harness.workload": run["workload"],
                "pheasant.harness.state": run["state"],
                # A tenant defaults to the asker; a span never names the person.
                "pheasant.harness.tenant": run.get("tenant")
                if run.get("tenant") != run.get("actor")
                else None,
                "pheasant.harness.result": result.get("status"),
                "pheasant.harness.destination": (
                    (run.get("request") or {}).get("destination") or {}
                ).get("adapter"),
                **{
                    f"pheasant.harness.usage.{k}": v
                    for k, v in usage.items()
                    if isinstance(v, (int, float))
                },
                # What the run's model calls cost, as the meter priced them (in
                # the catalog's currency); spans go to the operator's collector.
                **(
                    {
                        "pheasant.harness.cost": _money(cost["cost_micros"]),
                        "pheasant.harness.cost_currency": harness.config.models.currency,
                        "pheasant.harness.model_calls_priced": cost["model_calls"]
                        - cost["unpriced_calls"],
                        "pheasant.harness.model_calls_unpriced": cost["unpriced_calls"],
                    }
                    if cost
                    else {}
                ),
            },
            message=result.get("reason") if run["state"] != "succeeded" else None,
        )
    ]
    events = harness.state.rows(
        "SELECT seq, type, created_at FROM harness_events WHERE run_id=? ORDER BY seq",
        (run["id"],),
    )
    phase, since = None, start
    for event in events:
        kind = event["type"]
        nxt = _PHASES.get(kind) or (
            kind[4:] if kind.startswith("run.") and kind[4:] in TERMINAL else None
        )
        if nxt is None or nxt == phase:
            continue
        if phase is not None:
            spans.append(
                _span(
                    trace,
                    f"phase:{phase}:{since}",
                    f"{SPAN_PREFIX}.phase.{phase}",
                    root_id,
                    since,
                    event["created_at"],
                    True,
                    {"pheasant.harness.phase": phase},
                )
            )
        phase, since = nxt, float(event["created_at"])
        if nxt in TERMINAL:
            break
    for row in harness.state.rows(
        "SELECT a.attempt_id, a.step_id, a.status, a.error_class, a.started_at, a.finished_at, "
        "a.spent_json, s.action, s.capability FROM harness_attempts a JOIN harness_steps s "
        "ON s.run_id=a.run_id AND s.step_id=a.step_id WHERE a.run_id=? ORDER BY a.started_at",
        (run["id"],),
    ):
        spent = loads(row["spent_json"], {}) or {}
        spans.append(
            _span(
                trace,
                f"attempt:{row['attempt_id']}",
                f"{SPAN_PREFIX}.step.{row['action']}",
                root_id,
                row["started_at"],
                row["finished_at"] or row["started_at"],
                row["status"] in ("completed", "succeeded"),
                {
                    "pheasant.harness.step_id": row["step_id"],
                    "pheasant.harness.attempt_status": row["status"],
                    "pheasant.harness.capability": row["capability"],
                    "pheasant.harness.error_class": row["error_class"],
                    **{
                        f"pheasant.harness.spent.{k}": v
                        for k, v in spent.items()
                        if isinstance(v, (int, float))
                    },
                },
            )
        )
    for row in harness.state.rows(
        "SELECT id, connection, provider, action, method, host, outcome, status_code, bytes, "
        "policy_version, reason, at FROM harness_connection_calls WHERE run_id=? ORDER BY at",
        (run["id"],),
    ):
        spans.append(
            _span(
                trace,
                f"call:{row['id']}",
                f"{SPAN_PREFIX}.connection.{row['action']}",
                root_id,
                row["at"],
                row["at"],
                row["outcome"] == "allowed",
                {
                    "pheasant.connection.name": row["connection"],
                    "pheasant.connection.provider": row["provider"],
                    "http.request.method": row["method"],
                    "server.address": row["host"],
                    "pheasant.connection.outcome": row["outcome"],
                    "http.response.status_code": row["status_code"],
                    "pheasant.connection.bytes": row["bytes"],
                    "pheasant.connection.policy_version": row["policy_version"],
                },
                message=row["reason"] if row["outcome"] != "allowed" else None,
            )
        )
    for row in harness.state.rows(
        "SELECT operation_id, adapter, state, disposition, dispatch_count, created_at, updated_at "
        "FROM harness_effects WHERE run_id=? ORDER BY created_at",
        (run["id"],),
    ):
        spans.append(
            _span(
                trace,
                f"effect:{row['operation_id']}",
                f"{SPAN_PREFIX}.effect.{row['adapter']}",
                root_id,
                row["created_at"],
                row["updated_at"],
                row["state"] in ("committed", "reconciled"),
                {
                    "pheasant.harness.operation_id": row["operation_id"],
                    "pheasant.harness.effect_state": row["state"],
                    "pheasant.harness.disposition": row["disposition"],
                    "pheasant.harness.dispatches": row["dispatch_count"],
                },
            )
        )
    for row in harness.state.rows(
        "SELECT id, criterion_id, grader, outcome, created_at FROM harness_verifications "
        "WHERE run_id=? ORDER BY created_at",
        (run["id"],),
    ):
        spans.append(
            _span(
                trace,
                f"verify:{row['id']}",
                f"{SPAN_PREFIX}.verify",
                root_id,
                row["created_at"],
                row["created_at"],
                row["outcome"] == "pass",
                {
                    "pheasant.harness.criterion": row["criterion_id"],
                    "pheasant.harness.grader": row["grader"],
                    "pheasant.harness.outcome": row["outcome"],
                },
            )
        )
    return spans


def _exporting() -> bool:
    """Whether this process's OTLP exporter is attached (spans reach a collector)."""
    from pheasant.telemetry.destinations import exporting

    return exporting()


def emit_pending(harness: Any, limit: int = 25) -> int:
    """Emit the trace of every finished run not yet emitted. Returns how many."""
    marks = ",".join("?" for _ in TERMINAL)
    rows = harness.state.rows(
        f"SELECT r.id FROM harness_runs r LEFT JOIN harness_telemetry_traces t "
        f"ON t.kb_id=r.kb_id AND t.run_id=r.id WHERE r.kb_id=? AND r.state IN ({marks}) "
        f"AND t.run_id IS NULL ORDER BY r.updated_at LIMIT ?",
        (harness.kb_id, *TERMINAL, int(limit)),
    )
    emitted = 0
    for row in rows:
        run = harness.runs.get(row["id"])
        claimed = harness.state.execute_returning(
            "INSERT INTO harness_telemetry_traces(kb_id,run_id,trace_id,state,spans,duration_ms,"
            "exported,emitted_at) VALUES(?,?,?,?,0,?,0,?) ON CONFLICT (kb_id,run_id) DO NOTHING "
            "RETURNING run_id",
            (
                harness.kb_id,
                run["id"],
                trace_id(run["id"]),
                run["state"],
                (float(run["updated_at"]) - float(run["created_at"])) * 1000,
                now(),
            ),
        )
        if not claimed:
            continue  # another replica emitted it
        error = None
        try:
            spans = run_spans(harness, run)
            from pheasant.telemetry.sync_trace import emit

            emit(spans)
        except Exception as exc:  # noqa: BLE001 - telemetry never fails a run
            spans, error = [], f"{type(exc).__name__}: {exc}"
            logger.warning("harness trace for %s could not be emitted", run["id"], exc_info=True)
        exported = _exporting() and error is None
        harness.state.execute(
            "UPDATE harness_telemetry_traces SET spans=?, exported=?, export_error=? "
            "WHERE kb_id=? AND run_id=?",
            (len(spans), int(exported), error, harness.kb_id, run["id"]),
        )
        _count_run(run, spans, exported)
        emitted += 1
    if emitted:
        publish_gauges(harness)
    return emitted


def _count_run(run: dict, spans: list[dict], exported: bool) -> None:
    _metric("inc", "pheasant_harness_runs_total", workload=run["workload"], state=run["state"])
    _metric(
        "observe",
        "pheasant_harness_run_seconds",
        max(0.0, float(run["updated_at"]) - float(run["created_at"])),
        workload=run["workload"],
    )
    for span in spans:
        name, attrs = span["name"], span["attributes"]
        if name.startswith(f"{SPAN_PREFIX}.step."):
            _metric(
                "inc",
                "pheasant_harness_steps_total",
                action=name.rsplit(".", 1)[-1],
                status=str(attrs.get("pheasant.harness.attempt_status")),
            )
        elif name.startswith(f"{SPAN_PREFIX}.connection."):
            _metric(
                "inc",
                "pheasant_harness_connection_calls_total",
                provider=str(attrs.get("pheasant.connection.provider")),
                action=name.rsplit(".", 1)[-1],
                outcome=str(attrs.get("pheasant.connection.outcome")),
            )
        elif name == f"{SPAN_PREFIX}.verify":
            _metric(
                "inc",
                "pheasant_harness_verifications_total",
                outcome=str(attrs.get("pheasant.harness.outcome")),
            )
    _metric("inc", "pheasant_harness_traces_emitted_total", exported=str(exported).lower())


# -- destinations --------------------------------------------------------------------


def _observability(harness: Any) -> Any:
    return getattr(harness.config, "observability", None)


def destinations(harness: Any) -> list[dict]:
    """Every place harness telemetry goes, whether it is configured, and its last test.

    The rows are the region's own (`pheasant.telemetry.destinations`), so this tab
    and the Admin page's Telemetry tab agree -- including that Application
    Insights reached through Container Apps' managed agent is configured --
    with the two always-on rows saying what the harness puts there.
    """
    from pheasant.telemetry.destinations import describe

    rows = describe(_observability(harness))
    tests = _last_tests(harness)
    for row in rows:
        if row["id"] == "prometheus":
            row["where"] = "GET /metrics on every Pheasant process (pheasant_harness_*)"
        elif row["id"] == "stdout":
            row["where"] = "one otel.span JSON line per span in the process log"
            row["detail"] = (
                "Always on. Container Apps and Kubernetes ship stdout to Log Analytics / "
                "your log pipeline, so a run's trace is searchable there by its trace id."
            )
        elif row["id"] == "otlp" and row["configured"] and row.get("exporting"):
            row["detail"] = "Run traces are exported here as they finish."
        row["last_test"] = tests.get(row["id"])
    return rows


def _last_tests(harness: Any) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for row in harness.state.rows(
        "SELECT id, destination, ok, detail_json, actor, at FROM harness_telemetry_tests "
        "WHERE kb_id=? ORDER BY at DESC LIMIT 50",
        (harness.kb_id,),
    ):
        found.setdefault(
            row["destination"],
            {
                "id": row["id"],
                "ok": bool(row["ok"]),
                "at": row["at"],
                "actor": row["actor"],
                **loads(row["detail_json"], {}),
            },
        )
    return found


def _test_span(trace: str) -> dict:
    start = time.time()
    return _span(
        trace,
        "test",
        f"{SPAN_PREFIX}.telemetry_test",
        None,
        start,
        start + 0.001,
        True,
        {"pheasant.harness.test": True},
    )


def test_destination(harness: Any, destination_id: str, actor: str) -> dict:
    """Send one test signal to ``destination_id`` and record what happened."""
    from pheasant.telemetry.destinations import new_trace_id, send_test

    if destination_id == "prometheus":
        _metric("inc", "pheasant_harness_traces_emitted_total", 0.0, exported="test")
    trace = new_trace_id("harness-test")
    detail = send_test(
        _observability(harness),
        destination_id,
        _test_span(trace),
        metric_prefix="pheasant_harness_",
    )
    ok = detail["outcome"] == "sent"
    test_id = "tt_" + trace[:16]
    harness.state.execute(
        "INSERT INTO harness_telemetry_tests(kb_id,id,destination,ok,detail_json,actor,at) "
        "VALUES(?,?,?,?,?,?,?)",
        (harness.kb_id, test_id, destination_id, int(ok), json.dumps(detail), actor, now()),
    )
    return {"destination": destination_id, "ok": ok, "id": test_id, **detail}


# -- cost --------------------------------------------------------------------------


def record_run_cost(harness: Any, run_id: str, scope: str, counted: Any) -> None:
    """Add what a tick (``run``) or an attempt (``step:<action>``) spent to the run.

    ``counted`` is a ``telemetry.usage.CostTally``: the region's meter priced
    every call, exactly as the Usage tab's totals are priced. Additive, so a
    run advanced by two replicas in turn keeps both. Never raises: a cost that
    cannot be written costs the figure, not the run.
    """
    if counted is None or not counted.calls:
        return
    try:
        harness.state.execute(
            "INSERT INTO harness_run_costs(kb_id,run_id,scope,cost_micros,model_calls,"
            "unpriced_calls,input_tokens,output_tokens,updated_at) VALUES(?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT (kb_id,run_id,scope) DO UPDATE SET "
            "cost_micros=harness_run_costs.cost_micros+excluded.cost_micros, "
            "model_calls=harness_run_costs.model_calls+excluded.model_calls, "
            "unpriced_calls=harness_run_costs.unpriced_calls+excluded.unpriced_calls, "
            "input_tokens=harness_run_costs.input_tokens+excluded.input_tokens, "
            "output_tokens=harness_run_costs.output_tokens+excluded.output_tokens, "
            "updated_at=excluded.updated_at",
            (
                harness.kb_id,
                run_id,
                scope,
                int(counted.micros),
                int(counted.calls),
                int(counted.calls - counted.priced_calls),
                int(counted.input_tokens),
                int(counted.output_tokens),
                now(),
            ),
        )
    except Exception:  # noqa: BLE001 - telemetry never fails a run
        logger.warning("cost of harness run %s could not be recorded", run_id, exc_info=True)


def run_costs(harness: Any, run_ids: list[str]) -> dict[str, dict[str, dict]]:
    """Each run's recorded cost by scope: ``{run_id: {scope: row}}``."""
    found: dict[str, dict[str, dict]] = {}
    for start in range(0, len(run_ids), 500):
        chunk = run_ids[start : start + 500]
        if not chunk:
            continue
        marks = ",".join("?" for _ in chunk)
        for row in harness.state.rows(
            "SELECT run_id, scope, cost_micros, model_calls, unpriced_calls, input_tokens, "
            f"output_tokens FROM harness_run_costs WHERE kb_id=? AND run_id IN ({marks})",
            (harness.kb_id, *chunk),
        ):
            found.setdefault(row["run_id"], {})[row["scope"]] = {
                key: int(row[key] or 0)
                for key in (
                    "cost_micros",
                    "model_calls",
                    "unpriced_calls",
                    "input_tokens",
                    "output_tokens",
                )
            }
    return found


def _money(micros: int | None) -> float | None:
    return None if micros is None else round(micros / 1_000_000, 6)


def _operator(harness: Any) -> bool:
    from pheasant.services.usage import is_operator

    return is_operator(harness.config)


def cost_overview(harness: Any, runs: list[dict], window_hours: float) -> dict:
    """What harness work cost: the Usage tab's totals over the ``harness`` channel,
    and each run's, workload's and action's share, from ``harness_run_costs``.

    Every figure is the meter's, so they agree with Admin > Usage. Amounts are
    the operator's (``cost_visible``); an Admin a customer granted sees the
    calls and tokens and no money, exactly as on the Usage tab.
    """
    from pheasant.services.usage import channel_cost

    region = channel_cost(harness.services, "harness", hours=window_hours)
    visible = bool(region.get("cost_visible"))
    costs = run_costs(harness, [run["id"] for run in runs])
    by_workload: dict[str, dict[str, int]] = {}
    by_action: dict[str, dict[str, int]] = {}
    for run in runs:
        scopes = costs.get(run["id"], {})
        whole = scopes.get("run")
        if whole:
            bucket = by_workload.setdefault(
                run["workload"], {"runs": 0, "cost_micros": 0, "model_calls": 0}
            )
            bucket["runs"] += 1
            bucket["cost_micros"] += whole["cost_micros"]
            bucket["model_calls"] += whole["model_calls"]
        steps_micros = 0
        steps_calls = 0
        for scope, row in scopes.items():
            if not scope.startswith("step:"):
                continue
            steps_micros += row["cost_micros"]
            steps_calls += row["model_calls"]
            bucket = by_action.setdefault(scope[5:], {"cost_micros": 0, "model_calls": 0})
            bucket["cost_micros"] += row["cost_micros"]
            bucket["model_calls"] += row["model_calls"]
        if whole and whole["model_calls"] > steps_calls:
            # Planning and the coordinator's own judgements: the run's total
            # less what its attempts spent.
            bucket = by_action.setdefault("(planning)", {"cost_micros": 0, "model_calls": 0})
            bucket["cost_micros"] += max(0, whole["cost_micros"] - steps_micros)
            bucket["model_calls"] += whole["model_calls"] - steps_calls

    def money(micros: int) -> float | None:
        return _money(micros) if visible else None

    return {
        **region,
        "workloads": [
            {
                "workload": name,
                "runs": b["runs"],
                "model_calls": b["model_calls"],
                "cost": money(b["cost_micros"]),
            }
            for name, b in sorted(by_workload.items(), key=lambda kv: -kv[1]["cost_micros"])
        ],
        "actions": [
            {"action": name, "model_calls": b["model_calls"], "cost": money(b["cost_micros"])}
            for name, b in sorted(by_action.items(), key=lambda kv: -kv[1]["cost_micros"])
        ],
        "_runs": {
            run_id: {
                "cost": money(scopes["run"]["cost_micros"]),
                "model_calls": scopes["run"]["model_calls"],
                "unpriced_calls": scopes["run"]["unpriced_calls"],
            }
            for run_id, scopes in costs.items()
            if "run" in scopes
        },
    }


# -- overview ------------------------------------------------------------------------


def _number(value: Any) -> float | None:
    """A database aggregate as a JSON number (PostgreSQL's AVG is a decimal)."""
    return None if value is None else round(float(value), 3)


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return round(ordered[index], 1)


def overview(harness: Any, *, window_hours: float = 24 * 7, recent: int = 25) -> dict:
    """Everything an operator needs to see about the harness, over a window."""
    emit_pending(harness)
    publish_gauges(harness)
    since = now() - window_hours * 3600
    kb = harness.kb_id
    runs = [
        {
            **dict(row),
            "usage": loads(row["usage_json"], {}),
            "result": loads(row["result_json"], {}) or {},
            "budget": loads(row["budget_json"], {}),
        }
        for row in harness.state.rows(
            "SELECT id, workload, state, tenant, created_at, updated_at, usage_json, "
            "result_json, budget_json FROM harness_runs WHERE kb_id=? AND created_at>=? "
            "ORDER BY created_at DESC",
            (kb, since),
        )
    ]
    spent = spent_by_run(harness, [run["id"] for run in runs])
    for run in runs:
        run["usage"] = {**run["usage"], **spent.get(run["id"], {})}
    by_state: dict[str, int] = {}
    by_workload: dict[str, dict] = {}
    totals = {
        "model_calls": 0,
        "model_tokens": 0,
        "tool_calls": 0,
        "bytes_scanned": 0,
        "wall_seconds": 0.0,
    }
    durations: list[float] = []
    budget_stops = 0
    for run in runs:
        by_state[run["state"]] = by_state.get(run["state"], 0) + 1
        bucket = by_workload.setdefault(
            run["workload"], {"runs": 0, "succeeded": 0, "partial": 0, "failed": 0, "seconds": []}
        )
        bucket["runs"] += 1
        if run["state"] in ("succeeded", "partial", "failed"):
            bucket[run["state"]] += 1
        if run["state"] in TERMINAL:
            seconds = float(run["updated_at"]) - float(run["created_at"])
            durations.append(seconds)
            bucket["seconds"].append(seconds)
        for key in totals:
            value = run["usage"].get(key)
            if isinstance(value, (int, float)):
                totals[key] += value
        if str(run["result"].get("reason") or "").startswith("budget"):
            budget_stops += 1
    finished = sum(by_state.get(s, 0) for s in TERMINAL)
    workloads = {
        name: {
            "runs": b["runs"],
            "succeeded": b["succeeded"],
            "partial": b["partial"],
            "failed": b["failed"],
            "p50_seconds": _percentile(b["seconds"], 0.5),
            "p95_seconds": _percentile(b["seconds"], 0.95),
        }
        for name, b in sorted(by_workload.items())
    }
    steps = [
        {
            "action": row["action"],
            "status": row["status"],
            "n": int(row["n"]),
            "mean_seconds": _number(row["mean_seconds"]),
        }
        for row in harness.state.rows(
            "SELECT s.action, a.status, COUNT(*) AS n, "
            "AVG(COALESCE(a.finished_at, a.started_at) - a.started_at) AS mean_seconds "
            "FROM harness_attempts a JOIN harness_steps s ON s.run_id=a.run_id "
            "AND s.step_id=a.step_id JOIN harness_runs r ON r.id=a.run_id "
            "WHERE r.kb_id=? AND a.started_at>=? GROUP BY s.action, a.status "
            "ORDER BY s.action, a.status",
            (kb, since),
        )
    ]
    verifications = {
        row["outcome"]: int(row["n"])
        for row in harness.state.rows(
            "SELECT v.outcome, COUNT(*) AS n FROM harness_verifications v JOIN harness_runs r "
            "ON r.id=v.run_id WHERE r.kb_id=? AND v.created_at>=? GROUP BY v.outcome",
            (kb, since),
        )
    }
    deliveries = [
        {"adapter": row["adapter"], "state": row["state"], "n": int(row["n"])}
        for row in harness.state.rows(
            "SELECT e.adapter, e.state, COUNT(*) AS n FROM harness_effects e JOIN harness_runs r "
            "ON r.id=e.run_id WHERE r.kb_id=? AND e.created_at>=? GROUP BY e.adapter, e.state "
            "ORDER BY e.adapter, e.state",
            (kb, since),
        )
    ]
    calls = [
        {
            "provider": row["provider"],
            "action": row["action"],
            "outcome": row["outcome"],
            "n": int(row["n"]),
            "bytes": int(row["bytes"] or 0),
        }
        for row in harness.state.rows(
            "SELECT provider, action, outcome, COUNT(*) AS n, SUM(bytes) AS bytes "
            "FROM harness_connection_calls WHERE kb_id=? AND at>=? "
            "GROUP BY provider, action, outcome ORDER BY provider, action, outcome",
            (kb, since),
        )
    ]
    denials = [
        dict(row)
        for row in harness.state.rows(
            "SELECT connection, provider, action, resource, reason, run_id, at "
            "FROM harness_connection_calls WHERE kb_id=? AND at>=? AND outcome<>'allowed' "
            "ORDER BY at DESC LIMIT 10",
            (kb, since),
        )
    ]
    traces = {
        row["run_id"]: dict(row)
        for row in harness.state.rows(
            "SELECT run_id, trace_id, spans, exported, export_error, emitted_at "
            "FROM harness_telemetry_traces WHERE kb_id=? AND emitted_at>=?",
            (kb, since),
        )
    }
    cost = cost_overview(harness, runs, window_hours)
    per_run = cost.pop("_runs")
    recent_runs = []
    for run in runs[:recent]:
        trace = traces.get(run["id"])
        recent_runs.append(
            {
                "cost": per_run.get(run["id"], {}).get("cost"),
                "run_id": run["id"],
                "workload": run["workload"],
                "state": run["state"],
                "created_at": run["created_at"],
                "seconds": round(float(run["updated_at"]) - float(run["created_at"]), 1),
                "usage": run["usage"],
                "result": run["result"].get("status"),
                "reason": run["result"].get("reason"),
                "trace_id": (trace or {}).get("trace_id") or trace_id(run["id"]),
                "spans": (trace or {}).get("spans"),
                "trace": "emitted"
                if trace
                else ("pending" if run["state"] in TERMINAL else "live"),
                "exported": bool((trace or {}).get("exported")),
            }
        )
    emitted = len(traces)
    return {
        "window_hours": window_hours,
        "generated_at": now(),
        "runs": {
            "total": len(runs),
            "finished": finished,
            "by_state": by_state,
            "success_rate": round(by_state.get("succeeded", 0) / finished, 3) if finished else None,
            "p50_seconds": _percentile(durations, 0.5),
            "p95_seconds": _percentile(durations, 0.95),
            "budget_stops": budget_stops,
        },
        "workloads": workloads,
        "usage": totals,
        "cost": cost,
        "steps": steps,
        "verifications": verifications,
        "deliveries": deliveries,
        "connection_calls": calls,
        "recent_denials": denials,
        "approvals_pending": _count_waiting_approvals(harness),
        "effects_uncertain": _count_uncertain(harness),
        "traces": {
            "emitted": emitted,
            "exported": sum(1 for t in traces.values() if t["exported"]),
            "errors": sum(1 for t in traces.values() if t["export_error"]),
        },
        "recent_runs": recent_runs,
        "destinations": destinations(harness),
        "metrics": metric_values(),
    }


# -- the region's Telemetry tab ------------------------------------------------------


def summary(services: Any, window_hours: float) -> dict:
    """The harness's row on the Admin page's Telemetry tab (``Extension.telemetry``).

    A headline over the same tables as :func:`overview`, the names a collector
    stores, and KQL that finds them; the detail is this extension's own tab.
    """
    from pheasant_harness.context import harness_for

    harness = harness_for(services)
    since = now() - float(window_hours) * 3600
    states = {
        row["state"]: int(row["n"])
        for row in harness.state.rows(
            "SELECT state, COUNT(*) AS n FROM harness_runs WHERE kb_id=? AND created_at>=? "
            "GROUP BY state",
            (harness.kb_id, since),
        )
    }
    traced = harness.state.rows(
        "SELECT COUNT(*) AS n, COALESCE(SUM(exported),0) AS exported, "
        "COUNT(export_error) AS errors FROM harness_telemetry_traces "
        "WHERE kb_id=? AND emitted_at>=?",
        (harness.kb_id, since),
    )[0]
    finished = sum(states.get(state, 0) for state in TERMINAL)
    succeeded = states.get("succeeded", 0)
    return {
        "label": "Harness",
        "admin_tab": "telemetry",
        "headline": [
            {"label": "Runs", "value": str(sum(states.values())), "note": f"{finished} finished"},
            {
                "label": "Succeeded",
                "value": f"{round(100 * succeeded / finished)}%" if finished else "—",
                "note": f"{succeeded} of {finished}",
            },
            {
                "label": "Run traces",
                "value": str(int(traced["n"])),
                "note": f"{int(traced['exported'])} exported"
                + (f", {int(traced['errors'])} failed" if int(traced["errors"]) else ""),
            },
            {"label": "Waiting for approval", "value": str(_count_waiting_approvals(harness))},
            {"label": "Unconfirmed writes", "value": str(_count_uncertain(harness))},
        ],
        "signals": [
            {
                "kind": "traces",
                "name": f"{SPAN_PREFIX}.run, .phase.*, .step.*, .connection.*, .effect.*, .verify",
                "detail": "One trace per finished run, rebuilt from its journal; the trace id "
                "is derived from the run id. Also written to stdout.",
            },
            {
                "kind": "traces",
                "name": "http.model (inside a run step)",
                "detail": "Model calls a run makes; their tokens are on the Usage tab under "
                "the harness channel.",
            },
            {
                "kind": "metrics",
                "name": "pheasant_harness_* on /metrics",
                "detail": "Runs, steps, connection calls, verifications, traces emitted; live "
                "runs, approvals pending, uncertain effects.",
            },
            {"kind": "logs", "name": "pheasant_harness*", "detail": "Runner and run logs."},
        ],
        "queries": [
            {
                "label": "Harness runs by kind and state",
                "kql": "AppDependencies\n"
                f"| where TimeGenerated > ago({int(window_hours)}h) "
                f"and Name == '{SPAN_PREFIX}.run'\n"
                "| extend Workload=tostring(Properties['pheasant.harness.workload']),\n"
                "    State=tostring(Properties['pheasant.harness.state'])\n"
                "| summarize Runs=count(), p95_ms=percentile(DurationMs, 95) by Workload, State",
            },
            {
                "label": "Failed harness steps and refused connection calls",
                "kql": "AppDependencies\n"
                f"| where TimeGenerated > ago({int(window_hours)}h)\n"
                f"| where Name startswith '{SPAN_PREFIX}.' and Success == false\n"
                "| project TimeGenerated, Name, OperationId,\n"
                "    Run=tostring(Properties['pheasant.harness.run_id']),\n"
                "    Error=tostring(Properties['pheasant.harness.error_class'])\n"
                "| order by TimeGenerated desc",
            },
        ],
    }
