from __future__ import annotations

import json
import logging
import threading
import time
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import spend_book, workspace_scope
from pheasant.telemetry import usage as metering

logger = logging.getLogger(__name__)

REGION_CONTROLS = "region_controls"
PRICES_SECTION = "model_prices"
PRICE_FIELDS = ("input", "output", "cached_input")
MAX_PRICE_HISTORY = 200
DEFAULT_MONTHLY_LIMIT = 500.0
MAX_MONTHLY_LIMIT = 10_000_000.0
SPEND_TTL_SECONDS = 15.0
CONTROLS_TTL_SECONDS = 5.0
GROWING_MODES = frozenset({"incremental", "full"})


class SpendLimitReached(ValueError):
    status = 402
    code = "SPEND_LIMIT_REACHED"
    retryable = False

    def __init__(self, spent: float, limit: float, currency: str = "USD") -> None:
        self.spent = spent
        self.limit = limit
        self.currency = currency
        super().__init__(
            "This knowledge base has reached its monthly spend limit for models and paid "
            f"web search such as Exa ({_money(spent, currency)} of {_money(limit, currency)} "
            "this month, UTC). Answers, new embeddings and paid web search resume on the 1st, "
            "or when an operator admin raises the limit. Text search, browsing and reading "
            "still work."
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "error": str(self),
            "code": self.code,
            "retryable": self.retryable,
            "status": self.status,
        }


def _money(amount: float, currency: str) -> str:
    return f"${amount:,.2f}" if currency.upper() == "USD" else f"{amount:,.2f} {currency}"


def prices(config: Any) -> dict[str, tuple[float | None, float | None, float | None]]:
    models = getattr(config, "models", None)
    table: dict[str, tuple[float | None, float | None, float | None]] = {}
    if models is None:
        return table
    for entry in [*models.chat, *models.decisions, *models.embeddings]:
        price = (
            entry.input_price,
            getattr(entry, "output_price", None),
            getattr(entry, "cached_input_price", None),
        )
        if price[0] is None and price[1] is None:
            continue
        for name in {entry.model, entry.id}:
            table.setdefault(str(name), price)
    return table


def effective_prices(
    config: Any, overrides: dict[str, Any] | None
) -> dict[str, tuple[float | None, float | None, float | None]]:
    table = prices(config)
    models = getattr(config, "models", None)
    if not overrides or models is None:
        return table
    for entry in [*models.chat, *models.decisions, *models.embeddings]:
        override = overrides.get(str(entry.id))
        if not isinstance(override, dict):
            continue
        catalog = (
            entry.input_price,
            getattr(entry, "output_price", None),
            getattr(entry, "cached_input_price", None),
        )
        price = tuple(
            override[name] if name in override else catalog[index]
            for index, name in enumerate(PRICE_FIELDS)
        )
        for name in {entry.model, entry.id}:
            if price[0] is None and price[1] is None:
                table.pop(str(name), None)
            else:
                table[str(name)] = price  # type: ignore[assignment]
    return table


def micros(price: Any, fresh: int, written: int, cached: int) -> int | None:
    if price is None:
        return None
    p_in, p_out, p_cached = price
    if p_cached is None:
        p_cached = p_in
    return int(round(fresh * (p_in or 0.0) + written * (p_out or 0.0) + cached * (p_cached or 0.0)))


def read_price_overrides(config: Any, state: Any) -> dict[str, Any]:
    if state is None:
        return {}
    try:
        with workspace_scope.pool():
            rows = state.rows(
                "SELECT data_json, updated_at, updated_by FROM region_settings "
                "WHERE kb_id=? AND section=?",
                (config.knowledge_base_id, PRICES_SECTION),
            )
    except Exception:  # noqa: BLE001 - a store without the row prices as deployed
        return {}
    if not rows:
        return {}
    try:
        saved = json.loads(rows[0]["data_json"] or "{}")
    except ValueError:
        return {}
    if not isinstance(saved, dict):
        return {}
    saved["updated_at"] = rows[0]["updated_at"]
    saved["updated_by"] = rows[0]["updated_by"]
    return saved


def write_price_overrides(config: Any, state: Any, saved: dict[str, Any], actor: str) -> None:
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    body = {k: v for k, v in saved.items() if k not in {"updated_at", "updated_by"}}
    with workspace_scope.pool():
        state.execute(
            "INSERT INTO region_settings(kb_id, section, data_json, updated_at, updated_by) "
            "VALUES(?,?,?,?,?) ON CONFLICT(kb_id, section) DO UPDATE SET "
            "data_json=excluded.data_json, updated_at=excluded.updated_at, "
            "updated_by=excluded.updated_by",
            (config.knowledge_base_id, PRICES_SECTION, json.dumps(body), stamp, actor),
        )
    GUARD.forget()


def cost(row: dict[str, Any], table: dict[str, Any]) -> float | None:
    stored = row.get("cost_micros")
    if stored is not None:
        return int(stored) / 1_000_000
    price = table.get(row["model"])
    if price is None:
        return None
    fresh, written, cached = price
    cached = cached if cached is not None else fresh
    return (
        int(row["input_tokens"] or 0) * (fresh or 0.0)
        + int(row["output_tokens"] or 0) * (written or 0.0)
        + int(row["cached_input_tokens"] or 0) * (cached or 0.0)
    ) / 1_000_000


def month_start(now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    return now.date().replace(day=1).isoformat()


def configured_limit(config: Any) -> float | None:
    models = getattr(config, "models", None)
    if models is None:
        return DEFAULT_MONTHLY_LIMIT
    value = getattr(models, "monthly_spend_limit", DEFAULT_MONTHLY_LIMIT)
    return None if value is None else float(value)


def read_controls(config: Any, state: Any) -> dict[str, Any]:
    if state is None:
        return {}
    try:
        with workspace_scope.pool():
            rows = state.rows(
                "SELECT data_json, updated_at, updated_by FROM region_settings "
                "WHERE kb_id=? AND section=?",
                (config.knowledge_base_id, REGION_CONTROLS),
            )
    except Exception:  # noqa: BLE001 - a store without the row answers as provisioned
        return {}
    if not rows:
        return {}
    try:
        saved = json.loads(rows[0]["data_json"] or "{}")
    except ValueError:
        return {}
    if not isinstance(saved, dict):
        return {}
    saved.setdefault("updated_at", rows[0]["updated_at"])
    saved.setdefault("updated_by", rows[0]["updated_by"])
    return saved


def write_controls(config: Any, state: Any, saved: dict[str, Any], actor: str) -> None:
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    body = {k: v for k, v in saved.items() if k not in {"updated_at", "updated_by"}}
    with workspace_scope.pool():
        state.execute(
            "INSERT INTO region_settings(kb_id, section, data_json, updated_at, updated_by) "
            "VALUES(?,?,?,?,?) ON CONFLICT(kb_id, section) DO UPDATE SET "
            "data_json=excluded.data_json, updated_at=excluded.updated_at, "
            "updated_by=excluded.updated_by",
            (config.knowledge_base_id, REGION_CONTROLS, json.dumps(body), stamp, actor),
        )
    GUARD.forget()


def effective_limit(config: Any, saved: dict[str, Any]) -> float | None:
    if "monthly_spend_limit" in saved:
        value = saved["monthly_spend_limit"]
        return None if value is None else float(value)
    return configured_limit(config)


def month_spend(
    config: Any, state: Any, *, pending: bool = True, table: dict[str, Any] | None = None
) -> dict[str, Any]:
    first = month_start()
    if table is None:
        table = effective_prices(config, read_price_overrides(config, state).get("prices"))
    spent, unpriced = 0.0, set()

    def count(row: dict[str, Any]) -> None:
        nonlocal spent
        amount = cost(row, table)
        if amount is None:
            if row["input_tokens"] or row["output_tokens"]:
                unpriced.add(str(row["model"]))
            return
        spent += amount

    kinds = metering.PRICED_KINDS
    try:
        rows = state.rows(
            "SELECT model, (cost_micros IS NULL) AS unpriced, SUM(cost_micros) AS cost_micros, "
            "SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens, "
            "SUM(cached_input_tokens) AS cached_input_tokens FROM usage_daily "
            f"WHERE kb_id=? AND day>=? AND kind IN ({','.join('?' * len(kinds))}) "
            "GROUP BY model, (cost_micros IS NULL)",
            (config.knowledge_base_id, first, *kinds),
        )
    except Exception:  # noqa: BLE001 - no ledger yet reads as nothing spent
        rows = []
    for row in rows:
        count(dict(row))
    if pending:
        for row in metering.METER.pending_model_rows(first):
            count(row)
    return {"month": first[:7], "spent": spent, "unpriced_models": sorted(unpriced)}


class SpendGuard:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._config: Any = None
        self._state: Any = None
        self._controls: tuple[float, dict[str, Any]] | None = None
        self._prices: tuple[float, dict[str, Any]] | None = None
        self._ledger: tuple[float, str, float] | None = None

    @property
    def bound(self) -> bool:
        return self._state is not None

    def bind(self, config: Any, state: Any) -> None:
        with self._lock:
            self._config, self._state = config, state
            self._controls = self._prices = self._ledger = None
        if config.observability.usage:
            self.freeze_history()

    def unbind(self, state: Any = None) -> None:
        with self._lock:
            if state is not None and self._state is not state:
                return
            self._config = self._state = None
            self._controls = self._prices = self._ledger = None

    def forget(self) -> None:
        with self._lock:
            self._controls = self._prices = self._ledger = None

    def prices(self) -> dict[str, Any]:
        config, state = self._config, self._state
        if config is None:
            return {}
        now = time.monotonic()
        cached = self._prices
        if cached is not None and now - cached[0] < CONTROLS_TTL_SECONDS:
            return cached[1]
        table = effective_prices(config, read_price_overrides(config, state).get("prices"))
        with self._lock:
            self._prices = (now, table)
        return table

    def price_of(self, model: str | None) -> Any:
        return self.prices().get(str(model or "")) if self._config is not None else None

    def call_micros(self, model: str | None, fresh: int, written: int, cached: int) -> int | None:
        return micros(self.price_of(model), fresh, written, cached)

    def freeze_history(self) -> None:
        config, state = self._config, self._state
        marker = "usage_cost_frozen_v1"
        try:
            if state.rows("SELECT value FROM pheasant_schema_meta WHERE key=?", (marker,)):
                return
            from pheasant.persistence import usage_ledger

            frozen = usage_ledger.freeze_costs(state, config.knowledge_base_id, self.prices())
            state.execute(
                "INSERT INTO pheasant_schema_meta(key, value, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                "updated_at=excluded.updated_at",
                (marker, str(frozen), datetime.now(UTC).isoformat()),
            )
        except Exception:  # noqa: BLE001 - the next start tries again
            logger.warning("could not price the usage totals recorded before costs were stored")

    def controls(self) -> dict[str, Any]:
        config, state = self._config, self._state
        if state is None:
            return {}
        now = time.monotonic()
        cached = self._controls
        if cached is not None and now - cached[0] < CONTROLS_TTL_SECONDS:
            return cached[1]
        saved = read_controls(config, state)
        with self._lock:
            self._controls = (now, saved)
        return saved

    def _ledger_spend(self) -> float:
        now, month = time.monotonic(), month_start()
        cached = self._ledger
        if cached is not None and cached[1] == month and now - cached[0] < SPEND_TTL_SECONDS:
            return cached[2]
        spent = month_spend(self._config, self._state, pending=False, table=self.prices())["spent"]
        with self._lock:
            self._ledger = (now, month, spent)
        return spent

    def target(self) -> tuple[Any, Any]:
        return self._config, self._state

    def _metered_spend(self) -> float:
        spent = self._ledger_spend()
        table = self.prices()
        for row in metering.METER.pending_model_rows(month_start()):
            spent += cost(row, table) or 0.0
        return spent

    def month_bucket(self) -> spend_book.Bucket | None:
        config, state = self._config, self._state
        if state is None:
            return None
        limit = effective_limit(config, self.controls())
        if limit is None:
            return None
        return spend_book.Bucket(
            f"month:{config.knowledge_base_id}:{month_start()[:7]}",
            "this month's spend limit",
            round(limit * 1_000_000),
            round(self._metered_spend() * 1_000_000),
        )

    def refusal(self, used_micros: int) -> SpendLimitReached:
        config = self._config
        limit = effective_limit(config, self.controls()) or 0.0
        currency = getattr(getattr(config, "models", None), "currency", "USD") or "USD"
        return SpendLimitReached(used_micros / 1_000_000, limit, currency)

    def over(self) -> SpendLimitReached | None:
        bucket = self.month_bucket()
        if bucket is None or bucket.limit_micros is None:
            return None
        booked = spend_book.used(self._state, [bucket.key]).get(bucket.key)
        used = bucket.floor_micros
        if booked is not None:
            used = max(used, booked["spent"]) + booked["reserved"]
        return None if used < bucket.limit_micros else self.refusal(used)

    def check(self) -> None:
        refusal = self.over()
        if refusal is not None:
            raise refusal

    def suspended(self) -> dict[str, Any] | None:
        saved = self.controls()
        return saved if saved.get("suspended") else None


GUARD = SpendGuard()


def blocks(config: Any, mode: str, source_name: str = "") -> dict[str, Any] | None:
    if mode not in GROWING_MODES or not _embeds(config):
        return None
    refusal = GUARD.over()
    if refusal is None:
        return None
    logger.warning(
        "%s: sync skipped, this month's model spend (%.2f) has reached its limit (%.2f)",
        source_name or "source",
        refusal.spent,
        refusal.limit,
    )
    return {
        "reason": "spend limit reached",
        "spent": round(refusal.spent, 2),
        "limit": refusal.limit,
    }


def _embeds(config: Any) -> bool:
    settings = getattr(getattr(config, "search", None), "embeddings", None)
    if settings is None or not getattr(settings, "enabled", False):
        return False
    return str(getattr(settings, "provider", "")).lower() not in {"stub", "hash", "none", ""}
