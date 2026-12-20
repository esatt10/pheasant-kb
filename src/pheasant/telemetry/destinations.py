from __future__ import annotations

import json
import os
import socket
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Any

PROMETHEUS, STDOUT, OTLP, AZURE_MONITOR = "prometheus", "stdout", "otlp", "azure_monitor"
DESTINATIONS = (PROMETHEUS, STDOUT, OTLP, AZURE_MONITOR)
CONNECTION_STRING_ENV = "APPLICATIONINSIGHTS_CONNECTION_STRING"
CONTAINER_APP_ENV = "CONTAINER_APP_NAME"
AGENT_ENV_PREFIX = "CONTAINERAPP_OTEL_"


def sdk_installed() -> bool:
    try:
        import opentelemetry.sdk  # noqa: F401
    except ImportError:
        return False
    return True


def exporting() -> bool:
    try:
        from pheasant.telemetry.interactions import TRACING

        return bool(TRACING.enabled)
    except Exception:  # noqa: BLE001 - a status read never fails
        return False


def log_export_attached() -> bool:
    try:
        from pheasant.telemetry.interactions import TRACING

        return TRACING.logs is not None
    except Exception:  # noqa: BLE001
        return False


def process() -> dict[str, Any]:
    return {
        "service_name": os.environ.get("OTEL_SERVICE_NAME"),
        "role": os.environ.get("PHEASANT_ROLE"),
        "instance": socket.gethostname(),
        "container_app": os.environ.get(CONTAINER_APP_ENV),
        "container_app_revision": os.environ.get("CONTAINER_APP_REVISION"),
    }


def ingestion_host(connection_string: str) -> str | None:
    for part in connection_string.split(";"):
        key, _, value = part.partition("=")
        if key.strip().lower() == "ingestionendpoint" and value:
            return value.strip()
    return None


def _resolved(settings: Any, signal: str) -> tuple[str, str, dict[str, str], str | None]:
    from pheasant.telemetry.tracing import destination

    try:
        endpoint, protocol, headers = destination(settings, signal)
    except ValueError as exc:
        return "", "", {}, str(exc)
    return endpoint, protocol, headers, None


def _managed_agent(settings: Any) -> bool:
    if any(key.startswith(AGENT_ENV_PREFIX) for key in os.environ):
        return True
    explicit = getattr(settings, "otlp_endpoint", None)
    injected = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or os.environ.get(
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"
    )
    return bool(os.environ.get(CONTAINER_APP_ENV) and injected and not explicit)


def azure_monitor(settings: Any) -> dict[str, Any]:
    connection = os.environ.get(CONNECTION_STRING_ENV, "")
    endpoint, _, _, _ = _resolved(settings, "traces")
    if connection:
        return {
            "configured": True,
            "via": "connection_string",
            "where": ingestion_host(connection) or "connection string present",
            "detail": "A connection string is present on this container; spans reach "
            "Application Insights through the OTLP collector"
            + ("." if endpoint else ", but no OTLP endpoint is configured, so nothing is sent."),
        }
    if endpoint and _managed_agent(settings):
        return {
            "configured": True,
            "via": "container_apps_agent",
            "where": "Container Apps managed OpenTelemetry agent",
            "detail": "This replica exports to the environment's managed OpenTelemetry agent, "
            "which forwards traces and logs to Application Insights when the environment's "
            "destinations include it (deploy/terraform/azure-observability). The destination "
            "list lives on the environment and cannot be read from here: a test proves the "
            "agent accepted a span, and the query beside it proves Application Insights "
            "stored it. Application Insights takes no OTLP metrics; /metrics stays on "
            "Prometheus.",
        }
    return {
        "configured": False,
        "via": None,
        "where": "not configured",
        "detail": "Application Insights is reached through an OTLP collector: apply "
        "deploy/terraform/azure-observability (Container Apps' managed agent), or run a "
        f"collector and set {CONNECTION_STRING_ENV}.",
    }


def describe(settings: Any) -> list[dict[str, Any]]:
    endpoint, protocol, headers, problem = _resolved(settings, "traces")
    logs_endpoint, _, _, _ = _resolved(settings, "logs")
    sdk = sdk_installed()
    ratio = getattr(settings, "sample_ratio", 1.0)
    azure = azure_monitor(settings)
    if problem:
        otlp_detail = problem
    elif not endpoint:
        otlp_detail = (
            "Set observability.otlp_endpoint (or OTEL_EXPORTER_OTLP_ENDPOINT) to send traces "
            "and logs to a collector. Spans are still created and the interaction ledger "
            "still fills; nothing leaves the process."
        )
    elif not sdk:
        otlp_detail = (
            "Configured, but the OpenTelemetry SDK is not installed (pheasant[otel]), so "
            "nothing is exported; a test is sent as OTLP/JSON instead."
        )
    elif not exporting():
        otlp_detail = (
            "Configured, but this process has not attached its exporter yet (it attaches "
            "when the server starts)."
        )
    else:
        otlp_detail = (
            "Request, sync, dependency and extension spans are exported here as they "
            "finish, with pheasant* logs at INFO and above (credentials redacted)."
        )
    return [
        {
            "id": PROMETHEUS,
            "label": "Prometheus metrics",
            "kind": "metrics",
            "configured": True,
            "where": "GET /metrics on every Pheasant process",
            "detail": "Always on. Scrape it, or let Container Apps' Prometheus add-on do so.",
        },
        {
            "id": STDOUT,
            "label": "Span lines on stdout",
            "kind": "traces",
            "configured": True,
            "where": "one otel.span JSON line per sync and run span in the process log",
            "detail": "Always on. Container Apps and Kubernetes ship stdout to Log Analytics "
            "(ContainerAppConsoleLogs_CL), so a trace is searchable there by its id even "
            "without a collector.",
        },
        {
            "id": OTLP,
            "label": "OpenTelemetry collector (OTLP)",
            "kind": "traces, logs",
            "configured": bool(endpoint) and problem is None,
            "where": endpoint or "not configured",
            "protocol": protocol or None,
            "headers": sorted(headers),
            "logs_where": logs_endpoint or None,
            "sdk_installed": sdk,
            "exporting": exporting(),
            "log_export": log_export_attached(),
            "sample_ratio": 1.0 if ratio is None else float(ratio),
            "detail": otlp_detail,
        },
        {
            "id": AZURE_MONITOR,
            "label": "Azure Monitor / Application Insights",
            "kind": "traces, logs",
            **azure,
        },
    ]


def redact(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    hidden = {"where", "logs_where", "headers"}
    return [
        {
            key: ("hidden" if key in hidden and row.get(key) not in (None, [], "") else value)
            for key, value in row.items()
        }
        for row in rows
    ]


def trace_query(trace_id: str) -> str:
    return (
        "union AppRequests, AppDependencies, AppTraces\n"
        f'| where OperationId == "{trace_id}"\n'
        "| project TimeGenerated, Type, AppRoleName, Name, Success, DurationMs, Properties\n"
        "| order by TimeGenerated asc"
    )


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(float(epoch), UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def new_trace_id(salt: str) -> str:
    import hashlib

    return hashlib.sha256(f"{salt}\0{time.time_ns()}".encode()).hexdigest()[:32]


def test_span(settings: Any, trace_id: str, name: str, attributes: dict[str, Any]) -> dict:
    import hashlib

    from pheasant.telemetry.sync_trace import SPAN_TYPE

    start = time.time()
    role = os.environ.get("PHEASANT_ROLE")
    return {
        "type": SPAN_TYPE,
        "name": name,
        "kind": "INTERNAL",
        "trace_id": trace_id,
        "span_id": hashlib.sha256(f"{trace_id}\0test".encode()).hexdigest()[:16],
        "parent_span_id": None,
        "start_time": _iso(start),
        "end_time": _iso(start + 0.001),
        "duration_ms": 1.0,
        "status": {"code": "OK"},
        "resource": {
            "service.name": os.environ.get("OTEL_SERVICE_NAME")
            or str(getattr(settings, "service_name", None) or "pheasant"),
            "service.instance.id": socket.gethostname(),
            **({"pheasant.role": role} if role else {}),
        },
        "attributes": attributes,
    }


def _readable(span: dict) -> Any:
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import ReadableSpan
    from opentelemetry.trace import SpanContext, SpanKind, Status, StatusCode, TraceFlags

    def ns(value: str) -> int:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1e9)

    return ReadableSpan(
        name=span["name"],
        context=SpanContext(
            int(span["trace_id"], 16), int(span["span_id"], 16), False, TraceFlags(1)
        ),
        parent=None,
        kind=SpanKind.INTERNAL,
        resource=Resource.create(span["resource"]),
        attributes=span["attributes"],
        start_time=ns(span["start_time"]),
        end_time=ns(span["end_time"]),
        status=Status(StatusCode.OK),
    )


def otlp_json(span: dict, scope: str = "pheasant") -> bytes:
    def ns(iso: str) -> str:
        return str(
            int(
                datetime.strptime(iso, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC).timestamp()
                * 1e9
            )
        )

    def value(item: Any) -> dict:
        if isinstance(item, bool):
            return {"boolValue": item}
        if isinstance(item, int):
            return {"intValue": str(item)}
        if isinstance(item, float):
            return {"doubleValue": item}
        return {"stringValue": str(item)}

    return json.dumps(
        {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            {"key": k, "value": value(v)} for k, v in span["resource"].items()
                        ]
                    },
                    "scopeSpans": [
                        {
                            "scope": {"name": scope},
                            "spans": [
                                {
                                    "traceId": span["trace_id"],
                                    "spanId": span["span_id"],
                                    "name": span["name"],
                                    "kind": 1,
                                    "startTimeUnixNano": ns(span["start_time"]),
                                    "endTimeUnixNano": ns(span["end_time"]),
                                    "attributes": [
                                        {"key": k, "value": value(v)}
                                        for k, v in span["attributes"].items()
                                    ],
                                    "status": {"code": 1},
                                }
                            ],
                        }
                    ],
                }
            ]
        }
    ).encode()


def send_otlp(settings: Any, span: dict, scope: str = "pheasant") -> dict:
    from pheasant.telemetry.tracing import exporter

    endpoint, protocol, headers, problem = _resolved(settings, "traces")
    if problem:
        return {"outcome": "not_configured", "message": problem}
    if not endpoint:
        return {"outcome": "not_configured", "message": "no OTLP endpoint is configured"}
    started = time.perf_counter()
    try:
        from opentelemetry.sdk.trace.export import SpanExportResult

        sdk = True
    except ImportError:
        sdk = False
    if sdk:
        sender = exporter(settings, "traces")
        try:
            result = sender.export([_readable(span)])
        except Exception as exc:  # noqa: BLE001 - said, not raised
            return {
                "outcome": "unreachable",
                "via": f"OpenTelemetry SDK ({protocol})",
                "endpoint": endpoint,
                "message": f"{type(exc).__name__}: {exc}",
            }
        finally:
            sender.shutdown()
        ok = result == SpanExportResult.SUCCESS
        return {
            "outcome": "sent" if ok else "refused",
            "via": f"OpenTelemetry SDK ({protocol})",
            "endpoint": endpoint,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
            "message": "the collector accepted the test span"
            if ok
            else "the exporter reported a failure (see the process log)",
        }
    if protocol != "http/protobuf":
        return {
            "outcome": "unavailable",
            "endpoint": endpoint,
            "message": "a gRPC endpoint needs the OpenTelemetry SDK (pip install pheasant[otel])",
        }
    request = urllib.request.Request(
        endpoint,
        data=otlp_json(span, scope),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310 - operator's URL
            code = response.status
    except urllib.error.HTTPError as exc:
        code = exc.code
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return {
            "outcome": "unreachable",
            "via": "OTLP/JSON",
            "endpoint": endpoint,
            "message": str(getattr(exc, "reason", exc)),
        }
    return {
        "outcome": "sent" if 200 <= code < 300 else "refused",
        "via": "OTLP/JSON",
        "endpoint": endpoint,
        "status_code": code,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        "message": "the collector accepted the test span"
        if 200 <= code < 300
        else f"the collector answered HTTP {code}",
    }


def send_test(
    settings: Any, destination_id: str, span: dict, *, metric_prefix: str = "pheasant_"
) -> dict:
    if destination_id == PROMETHEUS:
        from pheasant.telemetry.metrics import REGISTRY

        series = sum(
            1
            for line in REGISTRY.render().splitlines()
            if line.startswith(metric_prefix) and not line.startswith("#")
        )
        detail = {
            "outcome": "sent",
            "message": f"{series} {metric_prefix}* series on /metrics in this process",
        }
    elif destination_id == STDOUT:
        from pheasant.telemetry.sync_trace import emit

        emit([span])
        detail = {
            "outcome": "sent",
            "message": "one otel.span line written to this process's stdout",
        }
    elif destination_id == OTLP:
        detail = send_otlp(settings, span, metric_prefix.rstrip("_").replace("_", "."))
    elif destination_id == AZURE_MONITOR:
        azure = azure_monitor(settings)
        if not azure["configured"]:
            detail = {"outcome": "not_configured", "message": azure["detail"]}
        else:
            detail = {
                **send_otlp(settings, span, metric_prefix.rstrip("_").replace("_", ".")),
                "through": "container_apps_agent"
                if azure["via"] == "container_apps_agent"
                else "otlp",
            }
            if detail["outcome"] == "sent":
                detail["message"] += (
                    "; Application Insights shows it within a few minutes (query below)"
                )
    else:
        raise ValueError(f"unknown telemetry destination: {destination_id}")
    detail["trace_id"] = span["trace_id"]
    if destination_id in (OTLP, AZURE_MONITOR) and detail["outcome"] == "sent":
        detail["query"] = trace_query(span["trace_id"])
    return detail
