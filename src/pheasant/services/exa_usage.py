from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import exa_calls, workspace_scope
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest

FEATURES = (
    "answer",
    "agentic",
    "search",
    "gtm",
    "similar",
    "page_history",
    "webset_preview",
    "webset_sync",
    "connection_check",
)
FAILED = ("error", "rejected", "out_of_budget", "rate_limited", "circuit_open", "busy", "deadline")


def _dollars(micros: int | None) -> float | None:
    return None if micros is None else round(int(micros) / 1_000_000, 6)


def _days(days: int) -> int:
    if not 1 <= int(days) <= 366:
        raise InvalidRequest("days must be between 1 and 366")
    return int(days)


def _since(days: int) -> str:
    return (datetime.now(UTC).date() - timedelta(days=days - 1)).isoformat()


def _everything(context: ServiceContext) -> bool:
    from pheasant.services.usage import is_operator

    if workspace_scope.is_pool():
        return True
    return workspace_scope.bound() is None and is_operator(context.config)


def _scope(context: ServiceContext, workspace: str | None) -> str | None:
    from pheasant.telemetry.usage import metered_workspace, workspace_token

    if not _everything(context):
        if workspace:
            raise InvalidRequest("only a region operator can read another workspace's Exa calls")
        return metered_workspace()
    return workspace_token(workspace) if workspace else None


def _name(context: ServiceContext, token: str) -> str:
    from pheasant.services.usage import default_workspace_id

    return token or default_workspace_id(context)


def _row(context: ServiceContext, row: dict[str, Any]) -> dict[str, Any]:
    redacted = bool(row["redacted"])
    return {
        "id": row["id"],
        "at": row["created_at"],
        "workspace": _name(context, row["workspace_id"]),
        "knowledge_base": row["kb_id"],
        "principal": row["principal"],
        "caller": row["caller"],
        "feature": row["feature"],
        "endpoint": row["endpoint"],
        "search_type": row["search_type"],
        "resolved_type": row["resolved_type"],
        "category": row["category"],
        "query": "" if redacted else row["subject"],
        "redacted": redacted,
        "requested": int(row["requested"]),
        "results": int(row["results"]),
        "cost_dollars": _dollars(row["cost_micros"]),
        "cost_micros": None if row["cost_micros"] is None else int(row["cost_micros"]),
        "cost_source": row["cost_source"],
        "latency_ms": int(row["latency_ms"]),
        "outcome": row["outcome"],
        "error": row["error"],
        "request_id": row["request_id"],
    }


def calls(
    context: ServiceContext,
    *,
    knowledge_base: str | None = None,
    workspace: str | None = None,
    feature: str | None = None,
    days: int = 30,
    limit: int = 100,
    before: str | None = None,
) -> dict[str, Any]:
    require_permission("security.manage")
    days = _days(days)
    if not 1 <= int(limit) <= 500:
        raise InvalidRequest("limit must be between 1 and 500")
    if feature and feature not in FEATURES:
        raise InvalidRequest(f"unknown feature {feature!r}; known: {', '.join(FEATURES)}")
    cursor = None
    if before:
        at, _, ident = before.partition("|")
        if not at or not ident:
            raise InvalidRequest("before must be the next value of an earlier page")
        cursor = (at, ident)
    scope = _scope(context, workspace)
    with workspace_scope.pool():
        rows = exa_calls.page(
            context.state,
            workspace=scope,
            kb_id=knowledge_base or None,
            feature=feature or None,
            since_day=_since(days),
            limit=int(limit) + 1,
            before=cursor,
        )
    more = len(rows) > int(limit)
    rows = rows[: int(limit)]
    last = rows[-1] if more and rows else None
    return {
        "calls": [_row(context, row) for row in rows],
        "next": f"{last['created_at']}|{last['id']}" if last else None,
        "workspace": None if scope is None else _name(context, scope),
        "days": days,
    }


def _blank() -> dict[str, Any]:
    return {"calls": 0, "results": 0, "cost_micros": 0, "estimated_micros": 0, "failed": 0}


def _add(into: dict[str, Any], row: dict[str, Any]) -> None:
    into["calls"] += row["calls"]
    into["results"] += row["results"]
    into["cost_micros"] += row["cost_micros"]
    into["estimated_micros"] += row["estimated_micros"]
    if row["outcome"] in FAILED:
        into["failed"] += row["calls"]


def _shown(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "calls": entry["calls"],
        "results": entry["results"],
        "cost_dollars": _dollars(entry["cost_micros"]),
        "estimated_dollars": _dollars(entry["estimated_micros"]),
        "failed": entry["failed"],
    }


def _status(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    from pheasant.services import search_providers

    if not kb_id:
        return {}
    try:
        return search_providers.exa_status(context, kb_id)
    except Exception:
        return {}


def spend(context: ServiceContext, *, days: int = 30) -> dict[str, Any]:
    from pheasant.telemetry.spend import month_start

    require_permission("security.manage")
    days = _days(days)
    everything = _everything(context)
    scope = _scope(context, None)
    with workspace_scope.pool():
        rows = exa_calls.totals(context.state, workspace=scope, since_day=_since(days))
    total = _blank()
    workspaces: dict[str, dict[str, Any]] = {}
    kbs: dict[tuple[str, str], dict[str, Any]] = {}
    features: dict[str, dict[str, Any]] = {}
    by_day: dict[str, dict[str, Any]] = {}
    outcomes: dict[str, int] = {}
    for row in rows:
        _add(total, row)
        _add(workspaces.setdefault(row["workspace_id"], _blank()), row)
        _add(kbs.setdefault((row["workspace_id"], row["kb_id"]), _blank()), row)
        _add(features.setdefault(row["feature"], _blank()), row)
        _add(by_day.setdefault(row["day"], _blank()), row)
        outcomes[row["outcome"]] = outcomes.get(row["outcome"], 0) + row["calls"]
    if not everything:
        workspaces.setdefault(scope or "", _blank())
    by_kb = []
    for (token, kb_id), entry in sorted(kbs.items()):
        status = _status(context, kb_id)
        by_kb.append(
            {
                "workspace": _name(context, token),
                "knowledge_base": kb_id,
                "calls": entry["calls"],
                "cost_dollars": _dollars(entry["cost_micros"]),
                "month_cost_dollars": status.get("spent_dollars"),
                "cap_dollars": status.get("cap_dollars"),
                "over_cap": bool(status.get("over_cap", False)),
            }
        )
    return {
        "days": days,
        "month": month_start()[:7],
        "totals": _shown(total),
        "by_workspace": [
            {"workspace": _name(context, token), **_shown(entry)}
            for token, entry in sorted(workspaces.items())
        ],
        "by_knowledge_base": by_kb,
        "by_feature": [
            {"feature": name, **_shown(entry)} for name, entry in sorted(features.items())
        ],
        "by_day": [{"day": day, **_shown(entry)} for day, entry in sorted(by_day.items())],
        "by_outcome": outcomes,
    }
