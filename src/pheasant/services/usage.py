"""What a region spent and did: the operator's and the admins' view of usage.

One implementation behind ``GET /usage`` and MCP ``get_usage`` (rule 13). It
reads the daily totals ``telemetry/usage.py`` keeps and answers the questions
a person running or selling a hosted region asks:

* **support**: is it being used, by how many people, how long does an answer
  take, how often does one fail, how big has the knowledge base grown against
  its ceiling;
* **cost**: tokens by model, and what they cost at the prices the operator
  *stated* in the catalog (``models.*.input_price`` ...). A model with no
  stated price is reported with its tokens and no cost, and named, so a total
  is never quietly short;
* **go-to-market**: who uses it (by person and by organization), on which
  surface, and how that moves by day.

Two audiences, one difference. An application Admin sees everything about
activity and tokens. **Cost is the operator's**: it is shown to the local
operator, the shared token and the admins the deployment pinned
(``security.entra.role_assignments``), and withheld from an Admin a customer
granted, who has no business knowing the operator's rates.

Latency percentiles are read off a fixed histogram, so they are the upper
bound of the bucket the percentile falls in, not an exact figure.
"""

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
from pheasant.telemetry import spend
from pheasant.telemetry import usage as metering
from pheasant.telemetry.surface import LABELS as SURFACE_LABELS
from pheasant.telemetry.surface import SURFACES

MAX_DAYS = 366
#: People listed by name; the rest are summed as one row, so a very large
#: region's reply stays a page.
MAX_PEOPLE = 200


class UsageNotEnabled(ServiceError):
    status = 404
    code = "USAGE_NOT_ENABLED"

    def __init__(self) -> None:
        super().__init__("This region keeps no usage totals (observability.usage is off)")


def is_operator(config: Any) -> bool:
    """Whether the caller runs the region, rather than having been granted into it."""

    identity = current_identity()
    if identity is None or not identity.is_person:
        return identity is None or "Admin" in identity.roles
    settings = config.security.entra
    if not settings.delegated_access:
        # Every role is the deployment's doing: an Admin is the operator's.
        return "Admin" in identity.roles
    pinned = settings.role_assignments or {}
    return identity.tenant_id == settings.tenant_id and pinned.get(identity.subject) == "Admin"


#: One pricing rule for the totals and the spend limit (``telemetry/spend.py``).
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
            # The last bucket has no upper bound: say "more than" its lower one.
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
    """How big the knowledge base is: what its ceiling is measured against."""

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
    """Prices for rows written before costs were stored.

    Each row's cost was fixed when its calls were made; the prices in force now
    only price a row recorded before then.
    """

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
        "cost": 0.0,
    }


def _add(into: dict[str, Any], row: dict[str, Any], prices: dict[str, Any]) -> None:
    kind = row["kind"]
    if kind == metering.ANSWER:
        into["questions"] += int(row["requests"])
    elif kind == metering.SEARCH:
        into["searches"] += int(row["requests"])
    elif kind == metering.EMBEDDING:
        into["model_calls"] += int(row["requests"])
        into["embedding_tokens"] += int(row["input_tokens"])
    else:
        into["model_calls"] += int(row["requests"])
        into["input_tokens"] += int(row["input_tokens"])
        into["output_tokens"] += int(row["output_tokens"])
        into["cached_input_tokens"] += int(row["cached_input_tokens"])
    if kind in metering.MODEL_KINDS:
        into["cost"] += _cost(row, prices) or 0.0


def window_days(hours: float) -> int:
    """The ledger is daily: the days, today included, that cover ``hours``."""

    return max(1, min(MAX_DAYS, math.ceil(float(hours) / 24)))


def channel_cost(context: ServiceContext, channel: str, *, hours: float) -> dict[str, Any]:
    """What one usage channel's model calls cost, priced exactly as ``describe`` prices them.

    For an extension's telemetry: the harness and GTM attribute their model
    calls to their own channel (``telemetry/usage.channel``), so this is the
    Usage tab's own arithmetic -- stored costs, the operator's prices for rows
    that predate them, unpriced models named -- over that channel alone. The
    ledger is daily, so the window is whole days (``window.days``). Cost is the
    operator's, as on the Usage tab (``cost_visible``); tokens are every
    Admin's. With usage metering off nothing is priced, and ``metered`` says so
    rather than reporting zero. The caller checks its own permission.
    """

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
    metering.METER.flush()  # so a reader sees what this process just counted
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
        # Named so a cost total is never read as complete when it is not.
        "unpriced_models": sorted(unpriced) if show_cost else [],
    }


def describe(context: ServiceContext, *, days: int = 30) -> dict[str, Any]:
    """Usage over the last ``days`` days, today included."""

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
    metering.METER.flush()  # so a reader sees what this process just counted
    today = datetime.now(UTC).date()
    first = today - timedelta(days=days - 1)
    kb_id = config.knowledge_base_id
    rows = usage_ledger.window(context.state, kb_id, first.isoformat(), today.isoformat())
    show_cost = is_operator(config)
    prices = _ledger_prices(context) if show_cost else {}
    home = config.security.entra.tenant_id
    names = {home: "operator", "": "(indexing and shared credentials)"}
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
        # The same totals keyed by the one surface vocabulary the ledger uses
        # (`telemetry/surface.py`), each with the drill-down that lists its
        # rows. Reported beside `by_channel` for one release; before this
        # vocabulary, `api` held the web app's traffic and the HTTP API's.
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
        # Named so a cost total is never read as complete when it is not.
        "unpriced_models": sorted(unpriced) if show_cost else [],
        "size": _size(context),
    }
