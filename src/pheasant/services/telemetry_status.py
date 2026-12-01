"""What the region tells an operator about its telemetry, and a test that proves a path.

One implementation behind ``GET /telemetry`` / ``POST /telemetry/test`` and MCP
``get_telemetry_status`` / ``test_telemetry_destination`` (rule 13); the Admin
page's Telemetry tab renders it.

Before this, the region's own export -- every API/MCP request span, every sync
trace, the PostgreSQL/NATS/model dependency spans, the bounded OTLP logs -- had
no place in the Admin page at all: the only destination list was the Harness
tab's, which described the same process-wide exporter as if it were the
harness's. This tab says, for the process that answered:

* **where** telemetry goes (`telemetry/destinations.py`), including that
  Application Insights reached through Container Apps' managed agent is
  connected, and each destination can be tested;
* **what** the region records and at what level of detail (sampling, UI
  events, the interaction ledger and its stage digest, usage metering);
* **which signals** exist, by name, so a collector query can find them, with
  KQL against the Log Analytics tables `deploy/terraform/azure-observability`
  documents;
* **each installed extension's** telemetry (``Extension.telemetry``), with a
  link to its own tab.

Reading is an Admin's (``security.manage``). The deployment's collector
addresses are an operator admin's, like cost (``services/usage.is_operator``):
an Admin a customer granted sees whether each path is connected, never where it
points. Sending a test is an operator admin's too, because it makes the region
call the operator's collector.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any

from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, usage
from pheasant.services.errors import InvalidRequest, OperatorRequired
from pheasant.telemetry import destinations

logger = logging.getLogger(__name__)

#: The windows the overview offers, in hours (an extension may use any).
MAX_WINDOW_HOURS = 24 * 90

#: Every signal the region itself emits. Names are what a collector stores, so a
#: query written against one keeps working: add to this list, do not rename.
SIGNALS: tuple[dict[str, str], ...] = (
    {
        "kind": "traces",
        "name": "<operation> (SERVER)",
        "detail": "One span per HTTP request and MCP tool call, named for the operation; "
        "its trace id is the interaction ledger row's and the Usage tab's.",
    },
    {
        "kind": "traces",
        "name": "pheasant.sync, pheasant.sync.<phase>",
        "detail": "One trace per sync: a root per source and a child per phase "
        "(listing, reading, indexing, embedding, ...). Also written to stdout.",
    },
    {
        "kind": "traces",
        "name": "postgresql.*, nats.publish, grpc.*, http.graph_service",
        "detail": "Dependency spans inside a request or sync: statements, queue "
        "publishes, preparation workers, the graph service.",
    },
    {
        "kind": "traces",
        "name": "http.model, http.model.stream, http.embeddings",
        "detail": "Model and embedding calls inside a request or sync, with the provider's "
        "latency; their tokens and cost are on the Usage tab.",
    },
    {
        "kind": "traces",
        "name": "service pheasant-ui",
        "detail": "Navigation and action spans from the web UI, when "
        "observability.ui_events is on (fixed identifiers only, no text or values).",
    },
    {
        "kind": "logs",
        "name": "pheasant*",
        "detail": "Application logs at INFO and above over OTLP, credentials redacted; "
        "console logs go to the platform's log pipeline regardless.",
    },
    {
        "kind": "metrics",
        "name": "pheasant_* on /metrics",
        "detail": "Prometheus counters, gauges and histograms (retrieval stages, queue "
        "depth, commit saturation, ...). Application Insights accepts no OTLP metrics, "
        "so these stay on Prometheus.",
    },
)

#: KQL against the Log Analytics workspace tables (AppRequests, AppDependencies,
#: AppTraces); Application Insights' own editor calls them requests,
#: dependencies and traces.
QUERIES: tuple[dict[str, str], ...] = (
    {
        "label": "Is anything arriving? (rows per table, last 30 minutes)",
        "kql": "union isfuzzy=true withsource=TableName\n"
        "  AppRequests, AppDependencies, AppTraces, ContainerAppConsoleLogs_CL\n"
        "| where TimeGenerated > ago(30m)\n"
        "| summarize Rows=count(), Latest=max(TimeGenerated) by TableName",
    },
    {
        "label": "Requests by tier and operation, last hour",
        "kql": "AppRequests\n"
        "| where TimeGenerated > ago(1h)\n"
        "| summarize Requests=count(), Failed=countif(Success == false),\n"
        "    p95_ms=percentile(DurationMs, 95) by AppRoleName, Name\n"
        "| order by Requests desc",
    },
    {
        "label": "Syncs by source and outcome, last day",
        "kql": "AppDependencies\n"
        "| where TimeGenerated > ago(1d) and Name == 'pheasant.sync'\n"
        "| extend Source=tostring(Properties['pheasant.source']),\n"
        "    Status=tostring(Properties['pheasant.sync.status'])\n"
        "| summarize Syncs=count(), p95_ms=percentile(DurationMs, 95) by Source, Status",
    },
    {
        "label": "Slowest model and embedding calls, last hour",
        "kql": "AppDependencies\n"
        "| where TimeGenerated > ago(1h) and Name startswith 'http.'\n"
        "| summarize Calls=count(), Failed=countif(Success == false),\n"
        "    p95_ms=percentile(DurationMs, 95) by Name, AppRoleName",
    },
    {
        "label": "Failures and warnings, last hour",
        "kql": "union\n"
        "  (AppRequests | where Success == false | project TimeGenerated, AppRoleName, "
        "What=Name, OperationId),\n"
        "  (AppDependencies | where Success == false | project TimeGenerated, AppRoleName, "
        "What=Name, OperationId),\n"
        "  (AppTraces | where SeverityLevel >= 2 | project TimeGenerated, AppRoleName, "
        "What=Message, OperationId)\n"
        "| where TimeGenerated > ago(1h)\n"
        "| order by TimeGenerated desc",
    },
)


def _is_operator(context: ServiceContext) -> bool:
    from pheasant.services.usage import is_operator

    return is_operator(context.config)


def _window(window_hours: Any) -> float:
    try:
        hours = float(window_hours)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest("window_hours must be a number of hours") from exc
    if not 0 < hours <= MAX_WINDOW_HOURS:
        raise InvalidRequest(f"window_hours must be between 0 and {MAX_WINDOW_HOURS}")
    return hours


def _recording(config: Any) -> dict[str, Any]:
    settings = config.observability
    interactions = settings.interactions
    ratio = settings.sample_ratio
    return {
        # What the exporter stamps on every span: the environment's name wins.
        "service_name": os.environ.get("OTEL_SERVICE_NAME") or settings.service_name,
        "sample_ratio": 1.0 if ratio is None else float(ratio),
        "ui_events": bool(settings.ui_events),
        "usage_metering": bool(settings.usage),
        "interaction_ledger": bool(interactions.enabled),
        "stage_sample_rate": float(interactions.stage_sample_rate or 0.0),
        "log_export": destinations.log_export_attached(),
    }


def _extensions(context: ServiceContext, hours: float) -> list[dict[str, Any]]:
    from pheasant.extensions import installed_extensions

    found = []
    for extension in installed_extensions():
        if extension.telemetry is None:
            continue
        row: dict[str, Any] = {"id": extension.id}
        try:
            row.update(dict(extension.telemetry(context, hours)))
        except Exception as exc:  # noqa: BLE001 - one extension never fails the tab
            logger.warning("telemetry summary of extension %s failed", extension.id, exc_info=True)
            row["error"] = f"{type(exc).__name__}: {exc}"
        row.setdefault("label", extension.id)
        # What its model calls cost: the Usage tab's own arithmetic over the
        # usage channel named after the extension (it wraps its work in
        # ``telemetry.usage.channel(<id>)``), never a figure it computes itself.
        try:
            row["cost"] = usage.channel_cost(context, extension.id, hours=hours)
        except Exception as exc:  # noqa: BLE001 - a cost read never fails the tab
            logger.warning("cost of extension %s could not be read", extension.id, exc_info=True)
            row["cost"] = {"channel": extension.id, "error": f"{type(exc).__name__}: {exc}"}
        found.append(row)
    return found


def describe(context: ServiceContext, window_hours: Any = 24) -> dict[str, Any]:
    """Where the region's telemetry goes, what it records, and each extension's."""
    require_permission("security.manage")
    hours = _window(window_hours)
    operator = _is_operator(context)
    rows = destinations.describe(context.config.observability)
    connected = [row["id"] for row in rows if row["configured"]]
    return {
        "knowledge_base": context.config.knowledge_base_id,
        "generated_at": time.time(),
        "window_hours": hours,
        "can_test": operator,
        "addresses_shown": operator,
        "answered_by": destinations.process(),
        "recording": _recording(context.config),
        "exported_off_box": destinations.OTLP in connected,
        "destinations": rows if operator else destinations.redact(rows),
        "signals": [dict(signal) for signal in SIGNALS],
        "queries": [dict(query) for query in QUERIES],
        "extensions": _extensions(context, hours),
    }


def test(context: ServiceContext, destination: str) -> dict[str, Any]:
    """Send one test span (or count series) to a destination and say what happened."""
    require_permission("security.manage")
    if not _is_operator(context):
        raise OperatorRequired("send a test to the deployment's telemetry destinations")
    if destination not in destinations.DESTINATIONS:
        raise InvalidRequest(
            f"unknown telemetry destination: {destination} "
            f"(one of {', '.join(destinations.DESTINATIONS)})"
        )
    settings = context.config.observability
    trace = destinations.new_trace_id("region-telemetry-test")
    span = destinations.test_span(
        settings, trace, "pheasant.telemetry_test", {"pheasant.test": True}
    )
    detail = destinations.send_test(settings, destination, span)
    return {"destination": destination, "ok": detail["outcome"] == "sent", **detail}
