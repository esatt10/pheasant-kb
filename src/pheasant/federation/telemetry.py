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
    "held",
    "card_held",
    "input_required",
    "auth_required",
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
    from pheasant.telemetry.interactions import current_trace

    active = current_trace()
    return (active[0], active[1]) if active else (None, None)
