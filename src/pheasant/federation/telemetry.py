"""What every live source call leaves behind: a span, two metrics and a row.

* A span ``pheasant.live.call`` per source per search, a child of the search
  or answer that asked, carrying the source, the tool, the outcome and the
  result count, so a trace in any OTLP backend shows each call with its time.
* ``pheasant_live_calls_total{source,outcome}`` and
  ``pheasant_live_call_seconds{source}``, in-memory like the retrieval
  counters, so nothing on the request path waits for a write.
* One ``live_calls`` row per call (``federation/audit.py``) with the call's
  trace and span ids, so the Usage drill-down and an operator's KQL join a row
  to its span. The other server's own steps are its to trace; pheasant's side
  ends at the call, and every call is here.
"""

from __future__ import annotations

from typing import Any

OUTCOMES = (
    "ok",
    "empty",
    "timeout",
    "unreachable",
    "refused",
    "not_connected",
    "no_search_tool",
    "rate_limited",
    "error",
)

COUNTERS = (
    (
        "pheasant_live_calls_total",
        "Calls to live sources, by source and outcome (ok, empty, timeout, "
        "unreachable, refused, not_connected, no_search_tool, rate_limited, "
        "error). A live source that only times out slows every search that "
        "includes it by its deadline.",
        ("source", "outcome"),
    ),
)


def register(registry: Any) -> None:
    """Register the live source metrics (``register_default_metrics`` calls this)."""

    for name, text, labels in COUNTERS:
        registry.counter(name, text, labels)
    registry.histogram(
        "pheasant_live_call_seconds",
        "Seconds one live source took to answer a search, deadline included.",
        ("source",),
        buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 2.5, 5.0, 10.0),
    )


def record(source: str, outcome: str, seconds: float) -> None:
    from pheasant.telemetry.metrics import REGISTRY

    REGISTRY.inc("pheasant_live_calls_total", source=source, outcome=outcome)
    REGISTRY.observe("pheasant_live_call_seconds", seconds, source=source)


def ids() -> tuple[str | None, str | None]:
    """The trace and span ids of the call in progress, when there are any."""

    from pheasant.telemetry.interactions import current_trace

    active = current_trace()
    return (active[0], active[1]) if active else (None, None)
