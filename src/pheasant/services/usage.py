from __future__ import annotations

import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import access_grants, size_limit, usage_ledger
from pheasant.security.authorization import require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest, ServiceError
from pheasant.services.identity_delegation import sign_in_options
from pheasant.telemetry import spend
from pheasant.telemetry import usage as metering
from pheasant.telemetry.surface import LABELS as SURFACE_LABELS
from pheasant.telemetry.surface import SURFACES

MAX_DAYS = 366
MAX_PEOPLE = 200


class UsageNotEnabled(ServiceError):
    status = 404
    code = "USAGE_NOT_ENABLED"

    def __init__(self) -> None:
        super().__init__("This region keeps no usage totals (observability.usage is off)")


def is_operator(config: Any) -> bool:
    identity = current_identity()
    if identity is None or not identity.is_person:
        return identity is None or "Admin" in identity.roles
    settings = config.security.entra
    if not settings.delegated_access:
        return "Admin" in identity.roles
    return settings.pinned().get((identity.tenant_id, identity.subject)) == "Admin"


_prices = spend.prices
_cost = spend.cost


def _percentile(buckets: list[int], fraction: float) -> int | None:
    total = sum(buckets)
    if not total:
        return None
    wanted, seen = fraction * total, 0
    for index, count in enumerate(buckets):
        seen += count
        if seen >= wanted:
            return (
                metering.BUCKETS_MS[index]
                if index < len(metering.BUCKETS_MS)
                else metering.BUCKETS_MS[-1] * 2
            )
    return None


def _latency(rows: list[dict[str, Any]]) -> dict[str, Any]:
    buckets = [sum(int(row[f"b{i}"]) for row in rows) for i in range(10)]
    count = sum(int(row["requests"]) for row in rows)
    errors = sum(int(row["errors"]) for row in rows)
    return {
        "count": count,
        "errors": errors,
        "mean_ms": round(sum(float(row["duration_ms"]) for row in rows) / count) if count else None,
        "p50_ms": _percentile(buckets, 0.50),
        "p95_ms": _percentile(buckets, 0.95),
        "over_ms": metering.BUCKETS_MS[-1] if buckets[-1] else None,
    }


def _size(context: ServiceContext) -> dict[str, Any]:
    def one(sql: str) -> int:
        try:
            rows = context.state.rows(sql)
            return int(next(iter(dict(rows[0]).values())) or 0) if rows else 0
        except Exception:  # noqa: BLE001 - a size is a nicety; usage must still answer
            return 0

    return {
        "sources": one("SELECT COUNT(*) FROM sources WHERE enabled=1"),
        "documents": one("SELECT COUNT(*) FROM artifacts"),
        "chunks": one("SELECT COUNT(*) FROM chunks"),
        **size_limit.describe(context.config, context.state),
    }


def _ledger_prices(context: ServiceContext) -> dict[str, Any]:
    config = context.config
    return spend.effective_prices(
        config, spend.read_price_overrides(config, context.state).get("prices")
    )


def _blank() -> dict[str, Any]:
    return {
        "questions": 0,
        "searches": 0,
        "model_calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_input_tokens": 0,
        "embedding_tokens": 0,
        "web_searches": 0,
        "web_search_cost": 0.0,
        "speech_cost": 0.0,
        "cost": 0.0,
    }


def _add(into: dict[str, Any], row: dict[str, Any], prices: dict[str, Any]) -> None:
    kind = row["kind"]
    if kind in (metering.CHUNKS_INDEXED, metering.CHUNKS_STORED):
        return
    if kind == metering.ANSWER:
        into["questions"] += int(row["requests"])
    elif kind == metering.SEARCH:
        into["searches"] += int(row["requests"])
    elif kind == metering.EMBEDDING:
        into["model_calls"] += int(row["requests"])
        into["embedding_tokens"] += int(row["input_tokens"])
    elif kind == metering.WEB_SEARCH:
        into["web_searches"] += int(row["requests"])
        amount = _cost(row, prices) or 0.0
        into["web_search_cost"] += amount
        into["cost"] += amount
        return
    elif kind == metering.SPEECH:
        amount = _cost(row, prices) or 0.0
        into["speech_cost"] += amount
        into["cost"] += amount
        return
    else:
        into["model_calls"] += int(row["requests"])
        into["input_tokens"] += int(row["input_tokens"])
        into["output_tokens"] += int(row["output_tokens"])
        into["cached_input_tokens"] += int(row["cached_input_tokens"])
    if kind in metering.MODEL_KINDS:
        into["cost"] += _cost(row, prices) or 0.0


def window_days(hours: float) -> int:
    return max(1, min(MAX_DAYS, math.ceil(float(hours) / 24)))


def channel_cost(context: ServiceContext, channel: str, *, hours: float) -> dict[str, Any]:
    config = context.config
    show_cost = is_operator(config)
    currency = config.models.currency if show_cost else None
    if not config.observability.usage:
        return {
            "channel": channel,
            "metered": False,
            "cost_visible": show_cost,
            "currency": currency,
            "note": "Usage metering is off (observability.usage), so model calls are not "
            "counted or priced.",
        }
    days = window_days(hours)
    metering.METER.flush()
    today = datetime.now(UTC).date()
    first = today - timedelta(days=days - 1)
    rows = [
        row
        for row in usage_ledger.window(
            context.state, config.knowledge_base_id, first.isoformat(), today.isoformat()
        )
        if (row["channel"] or "api") == channel and row["kind"] in metering.MODEL_KINDS
    ]
    prices = _ledger_prices(context) if show_cost else {}
    totals = _blank()
    by_model: dict[tuple[str, str], dict[str, Any]] = {}
    unpriced: set[str] = set()
    for row in rows:
        _add(totals, row, prices)
        entry = by_model.setdefault(
            (row["kind"], row["model"]),
            {"kind": row["kind"], "model": row["model"] or "(unnamed)", **_blank()},
        )
        _add(entry, row, prices)
        if _cost(row, prices) is None and (row["input_tokens"] or row["output_tokens"]):
            unpriced.add(row["model"] or "(unnamed)")

    def shown(entry: dict[str, Any]) -> dict[str, Any]:
        entry = {key: value for key, value in entry.items() if key not in ("questions", "searches")}
        entry["cost"] = round(entry["cost"], 4) if show_cost else None
        entry["web_search_cost"] = round(entry["web_search_cost"], 4) if show_cost else None
        return entry

    return {
        "channel": channel,
        "metered": True,
        "window": {"days": days, "from": first.isoformat(), "to": today.isoformat()},
        "cost_visible": show_cost,
        "currency": currency,
        "totals": shown(totals),
        "by_model": sorted(
            (shown(entry) for entry in by_model.values()),
            key=lambda m: (
                -(m["cost"] or 0.0),
                -(m["input_tokens"] + m["output_tokens"] + m["embedding_tokens"]),
            ),
        ),
        "unpriced_models": sorted(unpriced) if show_cost else [],
    }


def describe(context: ServiceContext, *, days: int = 30) -> dict[str, Any]:
    require_permission("security.manage")
    config = context.config
    if not config.observability.usage:
        raise UsageNotEnabled()
    try:
        days = int(days)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest(f"days must be a whole number; got {days!r}") from exc
    if not 1 <= days <= MAX_DAYS:
        raise InvalidRequest(f"days must be between 1 and {MAX_DAYS}")
    metering.METER.flush()
    today = datetime.now(UTC).date()
    first = today - timedelta(days=days - 1)
    kb_id = config.knowledge_base_id
    scope = _usage_scope()
    metered = usage_ledger.window(
        context.state, kb_id, first.isoformat(), today.isoformat(), workspace=scope
    )
    rows = [
        r for r in metered if r["kind"] not in (metering.CHUNKS_INDEXED, metering.CHUNKS_STORED)
    ]
    show_cost = is_operator(config)
    prices = _ledger_prices(context) if show_cost else {}
    home = config.security.entra.tenant_id
    names = {home: "operator", "": "(indexing and shared credentials)"}
    if config.security.entra.other_providers:
        names.update({p["tenant_id"]: p["name"] for p in sign_in_options(config.security.entra)})
    for tenant, org in access_grants.snapshot(context.state, kb_id).orgs.items():
        names[tenant] = org.get("display_name") or (org.get("domains") or [tenant])[0]

    blank = _blank

    def add(into: dict[str, Any], row: dict[str, Any]) -> None:
        _add(into, row, prices)

    totals = blank()
    by_day: dict[str, dict[str, Any]] = {
        (first + timedelta(days=offset)).isoformat(): blank() for offset in range(days)
    }
    by_model: dict[tuple[str, str], dict[str, Any]] = {}
    by_person: dict[tuple[str, str], dict[str, Any]] = defaultdict(blank)
    by_org: dict[str, dict[str, Any]] = defaultdict(blank)
    by_channel: dict[str, dict[str, Any]] = defaultdict(blank)
    last_seen: dict[tuple[str, str], str] = {}
    people_by_org: dict[str, set[str]] = defaultdict(set)
    unpriced: set[str] = set()
    for row in rows:
        add(totals, row)
        add(by_day.setdefault(row["day"], blank()), row)
        add(by_org[row["tenant_id"]], row)
        add(by_channel[row["channel"] or "api"], row)
        if row["principal"]:
            person = (row["tenant_id"], row["principal"])
            add(by_person[person], row)
            if row["kind"] in {metering.ANSWER, metering.SEARCH}:
                last_seen[person] = max(last_seen.get(person, ""), row["day"])
                people_by_org[row["tenant_id"]].add(row["principal"])
        if row["kind"] in metering.MODEL_KINDS:
            entry = by_model.setdefault(
                (row["kind"], row["model"]),
                {"kind": row["kind"], "model": row["model"] or "(unnamed)", **blank()},
            )
            add(entry, row)
            cost = _cost(row, prices)
            entry["priced"] = (
                (entry.get("priced", True) and cost is not None) if show_cost else None
            )
            if cost is None and (row["input_tokens"] or row["output_tokens"]):
                unpriced.add(row["model"] or "(unnamed)")

    def shown(entry: dict[str, Any]) -> dict[str, Any]:
        entry = dict(entry)
        entry["cost"] = round(entry["cost"], 4) if show_cost else None
        entry["web_search_cost"] = round(entry["web_search_cost"], 4) if show_cost else None
        return entry

    people = sorted(
        (
            {
                "principal": principal,
                "tenant_id": tenant,
                "organization": names.get(tenant, tenant),
                "last_active": last_seen.get((tenant, principal)),
                **shown(entry),
            }
            for (tenant, principal), entry in by_person.items()
        ),
        key=lambda p: (-(p["questions"] + p["searches"]), p["principal"]),
    )
    return {
        "knowledge_base": kb_id,
        "window": {"days": days, "from": first.isoformat(), "to": today.isoformat()},
        "currency": config.models.currency if show_cost else None,
        "cost_visible": show_cost,
        "totals": {**shown(totals), "active_people": len(last_seen)},
        "latency": {
            "answer": _latency([r for r in rows if r["kind"] == metering.ANSWER]),
            "search": _latency([r for r in rows if r["kind"] == metering.SEARCH]),
            "buckets_ms": list(metering.BUCKETS_MS),
        },
        "by_day": [{"day": day, **shown(entry)} for day, entry in sorted(by_day.items())],
        "by_model": sorted(
            (shown(entry) for entry in by_model.values()),
            key=lambda m: -(m["input_tokens"] + m["output_tokens"] + m["embedding_tokens"]),
        ),
        "by_organization": sorted(
            (
                {
                    "tenant_id": tenant,
                    "organization": names.get(tenant, tenant),
                    "active_people": len(people_by_org.get(tenant, ())),
                    **shown(entry),
                }
                for tenant, entry in by_org.items()
            ),
            key=lambda o: -(o["questions"] + o["searches"] + o["model_calls"]),
        ),
        "by_channel": [
            {"channel": name, **shown(entry)} for name, entry in sorted(by_channel.items())
        ],
        "by_surface": [
            {
                "surface": name,
                "label": SURFACE_LABELS.get(name, name),
                **shown(entry),
                "drill_down": {"tool": "list_usage_sessions", "modality": name}
                if name in SURFACES
                else None,
            }
            for name, entry in sorted(by_channel.items())
        ],
        "people": people[:MAX_PEOPLE],
        "people_omitted": max(0, len(people) - MAX_PEOPLE),
        "unpriced_models": sorted(unpriced) if show_cost else [],
        "size": _size(context),
        "workspace": None if scope is None else (scope or default_workspace_id(context)),
        "meters": meters(context, metered),
    }


def _usage_scope() -> str | None:
    from pheasant.persistence import workspace_scope

    if workspace_scope.is_pool():
        return None
    return metering.metered_workspace()


def default_workspace_id(context: ServiceContext) -> str:
    from pheasant.persistence import workspace_scope

    return workspace_scope.REGION.default_workspace or context.config.knowledge_base_id


def meters(context: ServiceContext, rows: list[dict[str, Any]]) -> dict[str, Any]:
    default = default_workspace_id(context)
    by_workspace: dict[str, dict[str, Any]] = {}
    latest: dict[str, str] = {}
    for row in rows:
        name = str(row.get("workspace_id") or "") or default
        entry = by_workspace.setdefault(
            name,
            {"searches": 0, "questions": 0, "chunks_indexed": 0, "chunks_stored": None},
        )
        kind = row["kind"]
        if kind == metering.SEARCH:
            entry["searches"] += int(row["requests"])
        elif kind == metering.ANSWER:
            entry["questions"] += int(row["requests"])
        elif kind == metering.CHUNKS_INDEXED:
            entry["chunks_indexed"] += int(row["requests"])
        elif kind == metering.CHUNKS_STORED and row["day"] >= latest.get(name, ""):
            latest[name] = row["day"]
            entry["chunks_stored"] = int(row["requests"])
    return {
        "by_workspace": [
            {"workspace": name, "chunks_stored_on": latest.get(name), **entry}
            for name, entry in sorted(by_workspace.items())
        ],
        "definitions": {
            "searches": "Searches run (search_context, POST /search, @search), per day.",
            "questions": "Questions answered.",
            "chunks_indexed": "Passages written by syncs in the window (re-indexing counts).",
            "chunks_stored": "Passages held, sampled once a day; the latest sample is shown.",
        },
    }
