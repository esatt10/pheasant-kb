"""What GTM research tells an operator, and every place it tells it.

GTM work happens in two places, and before this neither said anything an
operator could see beyond the HTTP request or sync around it:

* **Research runs** (``run_service``): a checkpoint in ``gtm_runs`` advanced
  one step at a time over HTTP, MCP or the CLI.
* **Company refreshes** (the ``gtm_research`` connector): a catalog's or a
  collection's company researched and described inside a sync.

Each now reports through the region's own channels:

* **Spans** -- ``pheasant.gtm.step`` around each run step (run id, phase before
  and after, pages, errors, web searches and tokens it added) and ``pheasant.gtm.refresh`` /
  ``pheasant.gtm.describe`` around a connector's research and its model
  description. Real SDK spans (`pheasant.telemetry.spans.span`), so they sit
  under the HTTP request or the sync that ran them, with the model calls
  (``http.model``) beneath them, and reach Application Insights through the
  region's collector. Company names and URLs are public research targets;
  the person who started a run is never an attribute.
* **Prometheus** -- ``pheasant_gtm_*`` counters for steps, refreshes, pages,
  web searches and errors, a step-time histogram, and gauges for runs by phase.
* **Usage** -- every model call made inside a step, refresh or description is
  attributed to the ``gtm`` channel, so Admin > Usage separates GTM's tokens
  and cost from chat's.
* **The overview** (:func:`overview`) -- runs by phase, errors by stage,
  pages and tokens, catalogs' companies by state, recent runs. Computed from
  the GTM tables, so every replica shows the same thing; it is what the Admin
  page's GTM tab renders, and what ``GET /gtm/telemetry`` / MCP
  ``gtm_telemetry`` return.
"""

from __future__ import annotations

import functools
import json
import logging
import time
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

SPAN_PREFIX = "pheasant.gtm"
CHANNEL = "gtm"
#: How many runs' checkpoints the overview reads (each can be megabytes).
MAX_RUNS_READ = 200
_STEP_BUCKETS = (0.5, 1, 2, 5, 10, 30, 60, 120, 300)
_METRICS: dict[str, tuple] = {
    "pheasant_gtm_steps_total": ("counter", "GTM research run steps", ("phase", "outcome")),
    "pheasant_gtm_step_seconds": ("histogram", "GTM research step wall time", ("phase",)),
    "pheasant_gtm_runs_started_total": ("counter", "GTM research runs started", ()),
    "pheasant_gtm_runs_completed_total": ("counter", "GTM research runs completed", ()),
    "pheasant_gtm_page_requests_total": (
        "counter",
        "Page requests GTM research made",
        ("where",),
    ),
    "pheasant_gtm_errors_total": ("counter", "Issues GTM research recorded", ("stage",)),
    "pheasant_gtm_web_searches_total": (
        "counter",
        "Web searches GTM research made through the region's search service",
        ("provider", "outcome"),
    ),
    "pheasant_gtm_renders_total": (
        "counter",
        "Script-built pages GTM asked the renderer for",
        ("outcome",),
    ),
    "pheasant_gtm_refreshes_total": (
        "counter",
        "GTM company refreshes and descriptions inside syncs",
        ("kind", "outcome"),
    ),
    "pheasant_gtm_refresh_seconds": ("histogram", "GTM company refresh wall time", ("kind",)),
    "pheasant_gtm_runs": ("gauge", "GTM research runs by phase", ("phase",)),
    "pheasant_gtm_catalog_companies": (
        "gauge",
        "Catalog companies by state",
        ("state",),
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
        if kind == "histogram":
            REGISTRY.histogram(name, help_text, labels, buckets=_STEP_BUCKETS)
        else:
            getattr(REGISTRY, kind)(name, help_text, labels)
    _REGISTERED = True


def _metric(method: str, name: str, value: float = 1.0, **labels: str) -> None:
    try:
        from pheasant.telemetry.metrics import REGISTRY

        ensure_metrics()
        getattr(REGISTRY, method)(name, value, **labels)
    except Exception:  # noqa: BLE001 - a metric is never load-bearing
        logger.debug("gtm metric %s failed", name, exc_info=True)


def metric_values() -> dict[str, list[dict]]:
    """The ``pheasant_gtm_*`` series as ``/metrics`` renders them, parsed."""
    from pheasant.telemetry.metrics import REGISTRY

    ensure_metrics()
    found: dict[str, list[dict]] = {name: [] for name in _METRICS}
    for line in REGISTRY.render().splitlines():
        if not line.startswith("pheasant_gtm_") or line.startswith("#"):
            continue
        series, _, value = line.rpartition(" ")
        name = series.partition("{")[0]
        base = next((m for m in _METRICS if name == m or name.startswith(m + "_")), None)
        if base is not None:
            found[base].append({"series": series, "value": float(value)})
    return found


# -- spans and attribution -----------------------------------------------------------


@contextmanager
def _attributed(name: str, attributes: dict[str, Any]):
    """A span named ``name`` with GTM's usage channel for everything inside it.

    Yields ``(span, tally)``: the tally is what the calls inside cost, priced by
    the region's meter exactly as Admin > Usage prices them.
    """
    from pheasant.telemetry.spans import span
    from pheasant.telemetry.usage import channel, tally

    with channel(CHANNEL), tally() as counted, span(name, attributes=attributes) as active:
        yield active, counted


def _cost_attributes(counted: Any) -> dict[str, Any]:
    """The span attributes for what a block's model calls cost (operator's collector)."""
    if counted is None or not counted.calls:
        return {}
    return {
        "pheasant.gtm.cost": round(counted.cost, 6),
        "pheasant.gtm.model_calls_priced": counted.priced_calls,
        "pheasant.gtm.model_calls_unpriced": counted.calls - counted.priced_calls,
    }


def add_cost(run: dict, counted: Any) -> None:
    """Add what one step cost to the run's checkpoint (``run["cost"]``).

    Kept on the checkpoint so a run's total survives restarts and replicas;
    every view a run's owner reads is an allowlist that leaves it out, because
    cost is the operator's.
    """
    if counted is None or not counted.calls:
        return
    held = run.setdefault("cost", {"micros": 0, "model_calls": 0, "unpriced_calls": 0})
    held["micros"] = int(held.get("micros", 0)) + int(counted.micros)
    held["model_calls"] = int(held.get("model_calls", 0)) + int(counted.calls)
    held["unpriced_calls"] = int(held.get("unpriced_calls", 0)) + int(
        counted.calls - counted.priced_calls
    )


def _set(active: Any, attributes: dict[str, Any]) -> None:
    if active is None:
        return
    for key, value in attributes.items():
        if value is not None:
            active.set_attribute(key, value)


def _progress(run: dict) -> dict[str, Any]:
    from pheasant_gtm import presentation

    tokens = presentation.token_usage(run)
    return {
        "phase": run.get("phase"),
        "pages": sum(task.get("attempts", 0) for task in run.get("tasks", [])),
        "errors": len(run.get("errors", [])),
        "decision_calls": run.get("decision_calls", 0),
        "web_searches": (run.get("web_search") or {}).get("searches", 0),
        "input_tokens": tokens.get("input_tokens") or 0,
        "output_tokens": tokens.get("output_tokens") or 0,
    }


@contextmanager
def step(run_id: str, run: dict | None):
    """Instrument one run step: ``run`` is the checkpoint as the step found it.

    Yields a callable the caller hands the checkpoint as the step left it.
    """
    before = _progress(run) if run else {}
    phase = str(before.get("phase") or "unknown")
    started = time.monotonic()
    after: dict[str, Any] = {}
    errors_before = list((run or {}).get("errors", []))

    counting: list[Any] = []

    def finished(updated: dict) -> None:
        if counting:
            add_cost(updated, counting[0])
        after.update(_progress(updated))
        for issue in updated.get("errors", [])[len(errors_before) :]:
            _metric("inc", "pheasant_gtm_errors_total", stage=str(issue.get("stage") or "unknown"))

    outcome = "failed"
    with _attributed(
        f"{SPAN_PREFIX}.step",
        {"pheasant.gtm.run_id": run_id, "pheasant.gtm.phase": phase},
    ) as (active, counted):
        counting.append(counted)
        try:
            yield finished
            if not after:
                outcome = "unchanged"
            elif after.get("phase") == "complete" and phase != "complete":
                outcome = "completed"
            elif after != before:
                outcome = "advanced"
            else:
                outcome = "unchanged"
        except Exception as exc:
            outcome = "busy" if type(exc).__name__ == "BusyRun" else "failed"
            _set(active, {"pheasant.gtm.error_class": type(exc).__name__})
            raise
        finally:
            seconds = time.monotonic() - started
            delta = {
                key: after.get(key, 0) - before.get(key, 0)
                for key in (
                    "pages",
                    "errors",
                    "input_tokens",
                    "output_tokens",
                    "decision_calls",
                    "web_searches",
                )
                if after
            }
            _set(
                active,
                {
                    "pheasant.gtm.outcome": outcome,
                    "pheasant.gtm.phase_after": after.get("phase"),
                    **{f"pheasant.gtm.added.{key}": value for key, value in delta.items()},
                    **_cost_attributes(counted),
                },
            )
            _metric("inc", "pheasant_gtm_steps_total", phase=phase, outcome=outcome)
            _metric("observe", "pheasant_gtm_step_seconds", seconds, phase=phase)
            if delta.get("pages"):
                _metric("inc", "pheasant_gtm_page_requests_total", delta["pages"], where="run")
            if outcome == "completed":
                _metric("inc", "pheasant_gtm_runs_completed_total")


def run_started() -> None:
    _metric("inc", "pheasant_gtm_runs_started_total")


def web_search(provider: str, outcome: str) -> None:
    """One search: ``results``, ``empty`` or ``unavailable`` (refused, unreachable)."""
    _metric("inc", "pheasant_gtm_web_searches_total", provider=provider, outcome=outcome)


def render_outcome(outcome: str) -> None:
    """One renderer call: ``rendered``, ``failed`` (unreachable, busy, refused
    by the renderer) or ``refused`` (GTM would not accept what came back)."""
    _metric("inc", "pheasant_gtm_renders_total", outcome=outcome)


def refresh_attributes(connector: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    """Which source and company a refresh or describe span is about. Research
    is handed the catalog ``row``, describing only its ``company_id``; both
    name the company, or the span's cost cannot be told per company."""

    row = kwargs.get("row")
    return {
        "pheasant.source": getattr(getattr(connector, "source", None), "name", None),
        "pheasant.gtm.company_id": (row.get("company_id") if row else None)
        or kwargs.get("company_id"),
    }


def record_cost(connector: Any, kind: str, company_id: str | None, counted: Any) -> None:
    """Add what one catalog company's research or describe pass cost to
    ``gtm_catalog_costs``. A catalog sync runs in the indexer's sync child,
    whose GTM spans reach no collector, so the table is how an operator reads
    cost per company. Best effort: bookkeeping never fails a sync."""

    if counted is None or not counted.calls or not company_id:
        return
    state = getattr(connector, "state", None)
    source = getattr(getattr(connector, "source", None), "name", None)
    if state is None or not source:
        return
    from pheasant_gtm import catalog_store

    try:
        catalog_store.add_cost(
            state,
            source,
            company_id,
            kind,
            micros=counted.micros,
            calls=counted.calls,
            unpriced=counted.calls - counted.priced_calls,
            day=datetime.now(UTC).date().isoformat(),
        )
    except Exception:  # noqa: BLE001 - cost bookkeeping is not the sync's work
        logger.warning("GTM could not record %s/%s's cost", source, company_id, exc_info=True)


def refresh(kind: str):
    """Decorate a connector method that researches (``refresh``) or describes
    (``describe``) a company inside a sync: a span, its metrics, and GTM's usage
    channel for the model calls it makes."""

    def decorate(method):
        @functools.wraps(method)
        def wrapped(self, *args, **kwargs):
            attributes = refresh_attributes(self, kwargs)
            started, outcome = time.monotonic(), "failed"
            with _attributed(
                f"{SPAN_PREFIX}.{kind}", {k: v for k, v in attributes.items() if v is not None}
            ) as (active, counted):
                try:
                    result = method(self, *args, **kwargs)
                    outcome = "ok"
                    return result
                except Exception as exc:
                    if type(exc).__name__ == "ResearchStopped":
                        outcome = "stopped"  # someone stopped it; not a failure
                    _set(active, {"pheasant.gtm.error_class": type(exc).__name__})
                    raise
                finally:
                    _set(active, {"pheasant.gtm.outcome": outcome, **_cost_attributes(counted)})
                    record_cost(self, kind, attributes["pheasant.gtm.company_id"], counted)
                    _metric("inc", "pheasant_gtm_refreshes_total", kind=kind, outcome=outcome)
                    _metric(
                        "observe",
                        "pheasant_gtm_refresh_seconds",
                        time.monotonic() - started,
                        kind=kind,
                    )

        return wrapped

    return decorate


# -- overview ------------------------------------------------------------------------


def _catalogs(state: Any, kb_id: str, now: float) -> list[dict]:
    rows = state.rows(
        "SELECT s.name AS source, s.last_status AS last_status, "
        "s.last_indexed_at AS last_indexed_at, COUNT(*) AS companies, "
        "COUNT(c.revision) AS published, "
        "SUM(CASE WHEN jsonb_exists(c.state_json::jsonb,'failed') THEN 1 ELSE 0 END) AS failed, "
        "SUM(CASE WHEN jsonb_exists(c.state_json::jsonb,'pending') THEN 1 ELSE 0 END) "
        "AS in_progress, "
        "SUM(CASE WHEN c.requested_at IS NOT NULL THEN 1 ELSE 0 END) AS requested, "
        "SUM(CASE WHEN c.checked_at IS NULL OR c.checked_at+c.refresh_seconds<=? "
        "THEN 1 ELSE 0 END) AS due, "
        "MAX(c.checked_at) AS last_checked "
        "FROM gtm_catalog_companies c JOIN sources s ON s.id=c.source_id "
        "WHERE s.knowledge_base_id=? AND c.removed_at IS NULL "
        "GROUP BY s.name, s.last_status, s.last_indexed_at "
        "ORDER BY s.name",
        (now, kb_id),
    )
    return [
        {
            "source": row["source"],
            "last_status": row["last_status"],
            "last_indexed_at": row["last_indexed_at"],
            "companies": int(row["companies"] or 0),
            "published": int(row["published"] or 0),
            "failed": int(row["failed"] or 0),
            "in_progress": int(row["in_progress"] or 0),
            "requested": int(row["requested"] or 0),
            "due": int(row["due"] or 0),
            "last_checked": None if row["last_checked"] is None else float(row["last_checked"]),
        }
        for row in rows
    ]


def _collections(state: Any, kb_id: str) -> list[dict]:
    rows = state.rows(
        "SELECT s.name AS source, s.last_status AS last_status, "
        "s.last_indexed_at AS last_indexed_at, g.payload_json AS payload "
        "FROM gtm_collection_state g JOIN sources s ON s.id=g.source_id "
        "WHERE s.knowledge_base_id=? ORDER BY s.name",
        (kb_id,),
    )
    found = []
    for row in rows:
        try:
            record = json.loads(row["payload"] or "{}")
        except ValueError:
            record = {}
        found.append(
            {
                "source": row["source"],
                "last_status": row["last_status"],
                "last_indexed_at": row["last_indexed_at"],
                "state": "failed"
                if record.get("failed")
                else "in_progress"
                if record.get("pending")
                else "published"
                if record.get("snapshot")
                else "new",
            }
        )
    return found


def _cost_block(services: Any, window_hours: float, totals: Any, visible: bool) -> dict | None:
    if services is None:
        return None
    from pheasant.services.usage import channel_cost

    region = channel_cost(services, CHANNEL, hours=window_hours)
    return {
        **region,
        # The research runs read in this window, from their checkpoints; the
        # channel total also holds catalog refreshes and descriptions.
        "runs": {
            "costed": int(totals["costed_runs"]),
            "cost": round(totals["cost_micros"] / 1_000_000, 6) if visible else None,
        },
    }


def _company_costs(state: Any, kb_id: str, window_hours: float) -> list[dict]:
    from pheasant_gtm import catalog_store

    since = (datetime.now(UTC) - timedelta(hours=float(window_hours))).date().isoformat()
    return [
        {
            **{key: entry[key] for key in ("source", "company_id", "model_calls")},
            "unpriced_calls": entry["unpriced_calls"],
            "cost": round(entry["micros"] / 1_000_000, 6),
            "by_kind": {
                kind: {
                    "cost": round(row["micros"] / 1_000_000, 6),
                    "model_calls": row["model_calls"],
                }
                for kind, row in sorted(entry["by_kind"].items())
            },
        }
        for entry in catalog_store.company_costs(state, kb_id, since)
    ]


def overview(
    state: Any,
    kb_id: str,
    *,
    window_hours: float = 168,
    recent: int = 25,
    services: Any = None,
) -> dict:
    """Everything an operator needs to see about GTM research, over a window.

    With the region's ``services``, ``cost`` is what GTM's model calls cost:
    the Usage tab's totals over the ``gtm`` channel (research runs, catalog
    refreshes and descriptions alike) and each run's own share from its
    checkpoint, both priced by the region's meter. Amounts are the operator's.
    """
    from pheasant_gtm import presentation, workflow

    visible = False
    if services is not None:
        from pheasant.services.usage import is_operator

        visible = is_operator(services.config)

    now = time.time()
    since = (datetime.now(UTC) - timedelta(hours=float(window_hours))).isoformat()
    total = int(
        state.rows(
            "SELECT COUNT(*) AS n FROM gtm_runs WHERE kb_id=? AND updated_at>=?", (kb_id, since)
        )[0]["n"]
    )
    rows = state.rows(
        "SELECT id, payload_json, lease_until, created_at, updated_at FROM gtm_runs "
        "WHERE kb_id=? AND updated_at>=? ORDER BY updated_at DESC LIMIT ?",
        (kb_id, since, MAX_RUNS_READ),
    )
    stamp = datetime.now(UTC).isoformat()
    phases: Counter[str] = Counter()
    errors: Counter[str] = Counter()
    totals = Counter()
    models: set[str] = set()
    recent_runs = []
    for row in rows:
        try:
            run = json.loads(row["payload_json"])
        except ValueError:
            continue
        current = run.get("version") == workflow.CHECKPOINT_VERSION
        phase = run.get("phase", "unknown") if current else "upgrade_required"
        phases[phase] += 1
        busy = bool(row["lease_until"] and row["lease_until"] > stamp)
        totals["paused"] += bool(run.get("paused"))
        totals["busy"] += busy
        if not current:
            continue
        progress = _progress(run)
        tokens = presentation.token_usage(run)
        models.update(tokens.get("models") or [])
        for issue in run.get("errors", []):
            errors[str(issue.get("stage") or "unknown")] += 1
        totals["pages"] += progress["pages"]
        totals["input_tokens"] += progress["input_tokens"]
        totals["output_tokens"] += progress["output_tokens"]
        totals["model_calls"] += tokens.get("calls") or 0
        totals["decision_calls"] += progress["decision_calls"]
        run_cost = run.get("cost") or {}
        totals["cost_micros"] += int(run_cost.get("micros", 0))
        totals["costed_runs"] += bool(run_cost)
        totals["documents"] += sum(
            1 for doc in run.get("documents", {}).values() if doc.get("attributed")
        )
        totals["quarantined"] += sum(
            1 for doc in run.get("documents", {}).values() if doc.get("quarantined")
        )
        if len(recent_runs) < recent:
            recent_runs.append(
                {
                    "run_id": row["id"],
                    "company": run.get("company"),
                    "website": run.get("website"),
                    "phase": phase,
                    "paused": bool(run.get("paused")),
                    "busy": busy,
                    "identity": (run.get("identity") or {}).get("status"),
                    "pages": progress["pages"],
                    "errors": progress["errors"],
                    "last_issue_stage": (run.get("errors") or [{}])[-1].get("stage")
                    if run.get("errors")
                    else None,
                    "model_calls": tokens.get("calls"),
                    "tokens": (progress["input_tokens"] + progress["output_tokens"]) or None,
                    "cost": round(int(run_cost.get("micros", 0)) / 1_000_000, 6)
                    if visible and run_cost
                    else None,
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                }
            )
    catalogs = _catalogs(state, kb_id, now)
    for phase, n in phases.items():
        _metric("set", "pheasant_gtm_runs", float(n), phase=phase)
    company_states = Counter()
    for catalog in catalogs:
        for key in ("published", "failed", "in_progress", "requested", "due"):
            company_states[key] += catalog[key]
    for key, n in company_states.items():
        _metric("set", "pheasant_gtm_catalog_companies", float(n), state=key)
    return {
        "window_hours": float(window_hours),
        "generated_at": now,
        "runs": {
            "total": total,
            "read": len(rows),
            "complete": phases.get("complete", 0),
            "by_phase": dict(sorted(phases.items())),
            "paused": totals["paused"],
            "busy": totals["busy"],
        },
        "research": {
            "page_requests": totals["pages"],
            "documents": totals["documents"],
            "quarantined": totals["quarantined"],
            "model_calls": totals["model_calls"],
            "decision_calls": totals["decision_calls"],
            "input_tokens": totals["input_tokens"],
            "output_tokens": totals["output_tokens"],
            "models": sorted(models),
        },
        "errors_by_stage": dict(errors.most_common()),
        "cost": _cost_block(services, window_hours, totals, visible),
        # Per catalog company, from `gtm_catalog_costs` (whole UTC days in the
        # window); the operator's, like every amount here.
        "company_costs": _company_costs(state, kb_id, window_hours) if visible else None,
        "recent_runs": recent_runs,
        "catalogs": catalogs,
        "collections": _collections(state, kb_id),
        "metrics": metric_values(),
    }


# -- the region's Telemetry tab ------------------------------------------------------


def summary(services: Any, window_hours: float) -> dict:
    """GTM's row on the Admin page's Telemetry tab (``Extension.telemetry``)."""
    data = overview(
        services.state, services.config.knowledge_base_id, window_hours=window_hours, recent=0
    )
    runs, research = data["runs"], data["research"]
    companies = sum(c["companies"] for c in data["catalogs"])
    failed = sum(c["failed"] for c in data["catalogs"])
    hours = int(window_hours)
    return {
        "label": "GTM research",
        "admin_tab": "telemetry",
        "headline": [
            {
                "label": "Research runs",
                "value": str(runs["total"]),
                "note": f"{runs['complete']} complete",
            },
            {
                "label": "Issues recorded",
                "value": str(sum(data["errors_by_stage"].values())),
                "note": ", ".join(list(data["errors_by_stage"])[:3]) or None,
            },
            # Model calls, tokens and cost are the region's ledger figures, which
            # the Telemetry tab draws beside this row (runs and refreshes alike).
            {"label": "Page requests", "value": f"{research['page_requests']:,}"},
            {
                "label": "Catalog companies",
                "value": str(companies),
                "note": f"{failed} failed last refresh" if failed else None,
            },
        ],
        "signals": [
            {
                "kind": "traces",
                "name": f"{SPAN_PREFIX}.step",
                "detail": "Each research run step, under its HTTP/MCP request: phase before "
                "and after, pages, issues and tokens it added.",
            },
            {
                "kind": "traces",
                "name": f"{SPAN_PREFIX}.refresh, {SPAN_PREFIX}.describe",
                "detail": "A catalog or collection company researched, and its model "
                "description, inside the sync (pheasant.sync) that ran it.",
            },
            {
                "kind": "metrics",
                "name": "pheasant_gtm_* on /metrics",
                "detail": "Steps by phase and outcome, step time, pages, issues by stage, "
                "refreshes, script-built pages rendered; runs by phase and catalog "
                "companies by state.",
            },
            {
                "kind": "logs",
                "name": "pheasant_gtm*",
                "detail": "Research and connector logs. Model tokens and cost are on the "
                "Usage tab under the gtm channel.",
            },
        ],
        "queries": [
            {
                "label": "GTM steps by phase and outcome",
                "kql": "AppDependencies\n"
                f"| where TimeGenerated > ago({hours}h) and Name == '{SPAN_PREFIX}.step'\n"
                "| extend Phase=tostring(Properties['pheasant.gtm.phase']),\n"
                "    Outcome=tostring(Properties['pheasant.gtm.outcome'])\n"
                "| summarize Steps=count(), p95_ms=percentile(DurationMs, 95) by Phase, Outcome",
            },
            {
                "label": "GTM company refreshes that failed",
                "kql": "AppDependencies\n"
                f"| where TimeGenerated > ago({hours}h)\n"
                f"| where Name in ('{SPAN_PREFIX}.refresh', '{SPAN_PREFIX}.describe') "
                "and Success == false\n"
                "| project TimeGenerated, Name, OperationId,\n"
                "    Source=tostring(Properties['pheasant.source']),\n"
                "    Company=tostring(Properties['pheasant.gtm.company_id']),\n"
                "    Error=tostring(Properties['pheasant.gtm.error_class'])",
            },
        ],
    }


def describe(services: Any, window_hours: Any = 168, knowledge_base: str | None = None) -> dict:
    """The operator's view of GTM research: ``GET /gtm/telemetry`` and MCP
    ``gtm_telemetry``. It spans every caller's runs, so it is an Admin's."""
    from pheasant.security.authorization import require_permission
    from pheasant.services.errors import InvalidRequest

    require_permission("security.manage")
    try:
        hours = float(window_hours)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest("window_hours must be a number of hours") from exc
    if not 0 < hours <= 24 * 90:
        raise InvalidRequest("window_hours must be between 0 and 2160")
    kb = services.knowledge_base(knowledge_base)
    return {
        "knowledge_base": kb,
        **overview(services.state, kb, window_hours=hours, services=services),
    }
