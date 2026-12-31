from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant import stage_clock
from pheasant.persistence import stage_latency
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest
from pheasant.telemetry import stage_ledger

MOST_DAYS = stage_latency.KEPT_DAYS


def attach(
    context: ServiceContext, kb_id: str, kind: str, payload: dict[str, Any], clock: Any
) -> None:
    payload["timings"] = report = clock.report()
    late = sorted(
        {one["stage"] for one in report["stages"] if one.get("outcome") == stage_clock.CUT_OFF}
    )
    if late:
        payload["cut_off"] = late
    stage_ledger.LEDGER.record(context.state, kb_id, kind, report)


@contextmanager
def searching(context: ServiceContext, request: Any):
    outer = stage_clock.current()
    if outer is not None:
        with stage_clock.stage("search"):
            yield lambda payload: payload
        return
    with stage_clock.clocked() as clock:

        def timed(payload: dict[str, Any]) -> dict[str, Any]:
            kb_id = str(payload.get("knowledge_base") or context.config.knowledge_base_id)
            attach(context, kb_id, stage_ledger.SEARCH, payload, clock)
            return payload

        yield timed


def describe(
    context: ServiceContext, knowledge_base: str | None = None, days: int = 7
) -> dict[str, Any]:
    require_permission("knowledge.use")
    try:
        days = int(days)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest("days must be a whole number") from exc
    if not 1 <= days <= MOST_DAYS:
        raise InvalidRequest(f"days must be from 1 to {MOST_DAYS}")
    kb_id = context.knowledge_base(knowledge_base)
    stage_ledger.LEDGER.flush(context.state)
    since = (datetime.now(UTC) - timedelta(days=days - 1)).date().isoformat()
    held: dict[tuple[str, str, str], dict[int, int]] = {}
    for row in stage_latency.read(context.state, kb_id, since):
        key = (str(row["kind"]), str(row["surface"]), str(row["stage"]))
        held.setdefault(key, {})[int(row["bucket"])] = int(row["n"])
    stages = [
        {
            "kind": kind,
            "surface": surface,
            "stage": stage,
            "count": sum(counts.values()),
            "p50_ms": stage_ledger.quantile(counts, 0.5),
            "p95_ms": stage_ledger.quantile(counts, 0.95),
        }
        for (kind, surface, stage), counts in sorted(held.items())
    ]
    return {
        "knowledge_base": kb_id,
        "days": days,
        "since": since,
        "precision": "each figure is read from duration buckets, within 20%",
        "stages": stages,
    }
