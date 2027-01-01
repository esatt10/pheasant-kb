from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pheasant import stage_clock
from pheasant.persistence import cache_key

logger = logging.getLogger(__name__)

BUCKETS_MS = (250, 500, 1000, 2000, 4000, 8000, 16000, 32000, 64000)
FLUSH_SECONDS = 30.0
CHAT, DECISION, EMBEDDING, ANSWER, SEARCH = "chat", "decision", "embedding", "answer", "search"
CHUNKS_INDEXED, CHUNKS_STORED = "chunks_indexed", "chunks_stored"
RERANK = "rerank"
MODEL_KINDS = (CHAT, DECISION, EMBEDDING, RERANK)
WEB_SEARCH = "web_search"
SPEECH = "speech"
PRICED_KINDS = (*MODEL_KINDS, WEB_SEARCH, SPEECH)

_CHANNEL: ContextVar[str] = ContextVar("pheasant_usage_channel", default="")
Key = tuple[str, str, str, str, str, str, str]


@contextmanager
def channel(name: str | None):
    token = _CHANNEL.set(str(name or ""))
    try:
        yield
    finally:
        _CHANNEL.reset(token)


def enter_channel(name: str | None) -> Any:
    return _CHANNEL.set(str(name or ""))


def leave_channel(token: Any) -> None:
    _CHANNEL.reset(token)


def current_channel() -> str:
    return _CHANNEL.get()


class RowUsage:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.answers = 0
        self.searches = 0
        self.calls = 0
        self.micros = 0
        self.unpriced: set[str] = set()
        self.models: dict[str, list[str]] = {}
        self.input_tokens = 0
        self.output_tokens = 0
        self.cached_input_tokens = 0
        self.embedding_tokens = 0

    def add_call(
        self,
        kind: str,
        model: str | None,
        micros: int | None,
        fresh: int,
        written: int,
        cached: int,
    ) -> None:
        name = str(model or "unknown")
        with self._lock:
            self.calls += 1
            seen = self.models.setdefault(kind, [])
            if name not in seen:
                seen.append(name)
            if kind == EMBEDDING:
                self.embedding_tokens += fresh
            else:
                self.input_tokens += fresh
                self.output_tokens += written
                self.cached_input_tokens += cached
            if micros is None:
                self.unpriced.add(name)
            else:
                self.micros += int(micros)

    def add_operation(self, name: str) -> None:
        with self._lock:
            if name == ANSWER:
                self.answers += 1
            elif name == SEARCH:
                self.searches += 1

    def summary(self) -> dict[str, Any]:
        with self._lock:
            if not self.calls:
                return {}
            return {
                "models": {kind: list(names) for kind, names in self.models.items()},
                "tokens": {
                    "input_tokens": self.input_tokens,
                    "output_tokens": self.output_tokens,
                    "cached_input_tokens": self.cached_input_tokens,
                    "embedding_tokens": self.embedding_tokens,
                    "model_calls": self.calls,
                },
                "cost": {
                    "micros": self.micros,
                    "amount": round(self.micros / 1_000_000, 6),
                    "unpriced_models": sorted(self.unpriced),
                },
            }


_ROW: ContextVar[RowUsage | None] = ContextVar("pheasant_row_usage", default=None)


@contextmanager
def row_usage(name: str | None = None):
    counting = RowUsage()
    token = _ROW.set(counting)
    surface = _CHANNEL.set(str(name)) if name else None
    try:
        yield counting
    finally:
        if surface is not None:
            _CHANNEL.reset(surface)
        _ROW.reset(token)


@dataclass
class Totals:
    requests: int = 0
    errors: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    reasoning_tokens: int = 0
    duration_ms: float = 0.0
    buckets: list[int] = field(default_factory=lambda: [0] * (len(BUCKETS_MS) + 1))
    cost_micros: int | None = None


def _add_cost(held: int | None, more: int | None) -> int | None:
    return held if more is None else (held or 0) + more


class CostTally:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.micros = 0
        self.calls = 0
        self.priced_calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.unpriced: set[str] = set()

    def add(self, model: str | None, micros: int | None, fresh: int, written: int) -> None:
        with self._lock:
            self.calls += 1
            self.input_tokens += fresh
            self.output_tokens += written
            if micros is None:
                self.unpriced.add(str(model or "unknown"))
            else:
                self.priced_calls += 1
                self.micros += int(micros)

    @property
    def cost(self) -> float:
        return self.micros / 1_000_000


_TALLIES: ContextVar[tuple[CostTally, ...]] = ContextVar("pheasant_cost_tallies", default=())


@contextmanager
def tally():
    counting = CostTally()
    token = _TALLIES.set((*_TALLIES.get(), counting))
    try:
        yield counting
    finally:
        _TALLIES.reset(token)


def workspace_token(workspace: str) -> str:
    from pheasant.persistence import workspace_scope

    if not workspace or workspace in (workspace_scope.ALL, workspace_scope.NONE):
        return ""
    return "" if workspace == workspace_scope.REGION.default_workspace else workspace


def metered_workspace() -> str:
    from pheasant.persistence import workspace_scope

    return workspace_token(workspace_scope.bound() or "")


def bucket_of(milliseconds: float) -> int:
    for index, bound in enumerate(BUCKETS_MS):
        if milliseconds <= bound:
            return index
    return len(BUCKETS_MS)


def _int(value: Any) -> int:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else 0


def _channel_for(kind: str) -> str:
    name = _CHANNEL.get()
    if name:
        return name
    from pheasant.telemetry.metrics import REGISTRY
    from pheasant.telemetry.surface import UNATTRIBUTED

    REGISTRY.inc("pheasant_usage_unattributed_total", kind=kind)
    return UNATTRIBUTED


class Meter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[Key, Totals] = {}
        self._inflight: dict[Key, Totals] = {}
        self._target: tuple[Any, str] | None = None
        self._mirror: Any = None
        self._mirror_source: Any = None
        self._mirror_failing = False
        self._flushed_at = time.monotonic()
        self._flushing = False
        self._sampled: tuple[int, str] | None = None

    @property
    def bound(self) -> bool:
        return self._target is not None

    def bind(self, state: Any, kb_id: str, mirror: Any = None) -> None:
        if self._target is not None and self._target[0] is not state:
            self.flush()
        with self._lock:
            self._target = (state, str(kb_id))
            self._mirror = mirror
            self._mirror_source = None

    def bind_for(self, config: Any, state: Any) -> None:
        from pheasant.telemetry.spend import GUARD

        GUARD.bind(config, state)
        if not config.observability.usage:
            return
        self.bind(state, config.knowledge_base_id, None)
        self._mirror_source = config
        self._open_mirror()

    def _open_mirror(self) -> Any:
        if self._mirror is None and self._mirror_source is not None:
            from pheasant.persistence import fleet_store

            try:
                self._mirror = fleet_store.open_store(self._mirror_source)
            except Exception:  # noqa: BLE001 - a directory that is down costs the mirror only
                logger.debug("fleet directory unavailable for usage mirroring", exc_info=True)
        return self._mirror

    def unbind(self, state: Any = None) -> None:
        if self._target is None or (state is not None and self._target[0] is not state):
            return
        self.flush()
        with self._lock:
            self._target = None
            self._mirror = None
            self._mirror_source = None
            self._rows.clear()
            self._inflight = {}

    def _key(self, kind: str, model: str, workspace: str | None = None) -> Key:
        from pheasant.security.identity import current_identity

        identity = current_identity()
        person = identity is not None and identity.is_person
        return (
            datetime.now(UTC).date().isoformat(),
            kind,
            model,
            (identity.tenant_id if person else "") or "",
            (identity.principal if identity is not None else "") or "",
            _channel_for(kind),
            metered_workspace() if workspace is None else workspace,
        )

    def count(self, kind: str, amount: int, *, workspace: str | None = None) -> None:
        if self._target is None or amount <= 0:
            return
        with self._lock:
            row = self._rows.setdefault(self._key(kind, "", workspace), Totals())
            row.requests += int(amount)
        self._maybe_flush()

    def sample_stored(self, state: Any, kb_id: str) -> None:
        from pheasant.persistence import usage_ledger, workspace_scope

        day = datetime.now(UTC).date().isoformat()
        if self._sampled == (cache_key.of(state), day):
            return
        self._sampled = (cache_key.of(state), day)
        try:
            with workspace_scope.pool():
                rows = state.rows(
                    "SELECT workspace_id, COUNT(*) AS n FROM chunks GROUP BY workspace_id", ()
                )
                for row in rows:
                    usage_ledger.sample(
                        state,
                        kb_id,
                        day,
                        CHUNKS_STORED,
                        int(row["n"] or 0),
                        workspace=workspace_token(str(row["workspace_id"] or "")),
                    )
        except Exception:  # noqa: BLE001 - a sample missed today is taken tomorrow
            logger.debug("chunks stored could not be sampled", exc_info=True)

    def model_call(  # noqa: PLR0913 - one argument per reported figure
        self,
        kind: str,
        model: str | None,
        input_tokens: Any = None,
        output_tokens: Any = None,
        cached_input_tokens: Any = None,
        reasoning_tokens: Any = None,
        *,
        cached_included: bool = False,
    ) -> None:
        stage_clock.model_called(model)
        stage_clock.model_used(input_tokens, output_tokens, cached_input_tokens, cached_included)
        cached = _int(cached_input_tokens)
        fresh = max(0, _int(input_tokens) - (cached if cached_included else 0))
        written = _int(output_tokens)
        row = _ROW.get()
        from pheasant.telemetry import spend_hold

        held = spend_hold.current()
        if held is not None:
            from pheasant.telemetry.spend import GUARD as PRICING

            reported = isinstance(input_tokens, int) and not isinstance(input_tokens, bool)
            held.paid(PRICING.call_micros(model, fresh, written, cached) if reported else None)
        if self._target is None:
            if row is not None:
                row.add_call(kind, model, None, fresh, written, cached)
            return
        from pheasant.telemetry.spend import GUARD

        spent = GUARD.call_micros(model, fresh, written, cached)
        from pheasant.telemetry import answer_spend

        answer_spend.record(spent, model)
        for counting in _TALLIES.get():
            counting.add(model, spent, fresh, written)
        if row is not None:
            row.add_call(kind, model, spent, fresh, written, cached)
        with self._lock:
            row = self._rows.setdefault(self._key(kind, str(model or "")), Totals())
            row.requests += 1
            row.input_tokens += fresh
            row.output_tokens += written
            row.cached_input_tokens += cached
            row.reasoning_tokens += _int(reasoning_tokens)
            row.cost_micros = _add_cost(row.cost_micros, spent)
        self._maybe_flush()

    def priced_call(
        self,
        kind: str,
        model: str,
        cost_micros: int | None,
        seconds: float,
        *,
        ok: bool = True,
        workspace: str | None = None,
    ) -> None:
        from pheasant.telemetry import spend_hold

        held = spend_hold.current()
        if held is not None and ok:
            held.paid(cost_micros)
        if self._target is None:
            return
        milliseconds = max(0.0, float(seconds) * 1000.0)
        with self._lock:
            row = self._rows.setdefault(self._key(kind, str(model or ""), workspace), Totals())
            row.requests += 1
            row.errors += 0 if ok else 1
            row.duration_ms += milliseconds
            row.buckets[bucket_of(milliseconds)] += 1
            row.cost_micros = _add_cost(
                row.cost_micros, None if cost_micros is None else int(cost_micros)
            )
        self._maybe_flush()

    def pending_model_rows(self, since_day: str) -> list[dict[str, Any]]:
        with self._lock:
            held = [*self._rows.items(), *self._inflight.items()]
        return [
            {
                "model": key[2],
                "input_tokens": totals.input_tokens,
                "output_tokens": totals.output_tokens,
                "cached_input_tokens": totals.cached_input_tokens,
                "cost_micros": totals.cost_micros,
            }
            for key, totals in held
            if key[1] in PRICED_KINDS and key[0] >= since_day
        ]

    @contextmanager
    def timed(self, name: str) -> Iterator[None]:
        began, ok = time.perf_counter(), False
        try:
            yield
            ok = True
        finally:
            self.operation(name, time.perf_counter() - began, ok=ok)

    def operation(self, name: str, seconds: float, *, ok: bool = True) -> None:
        row = _ROW.get()
        if row is not None:
            row.add_operation(name)
        if self._target is None:
            return
        milliseconds = max(0.0, float(seconds) * 1000.0)
        with self._lock:
            row = self._rows.setdefault(self._key(name, ""), Totals())
            row.requests += 1
            row.errors += 0 if ok else 1
            row.duration_ms += milliseconds
            row.buckets[bucket_of(milliseconds)] += 1
        self._maybe_flush()

    def _maybe_flush(self) -> None:
        if time.monotonic() - self._flushed_at < FLUSH_SECONDS:
            return
        with self._lock:
            if self._flushing:
                return
            self._flushing = True
        threading.Thread(target=self._background, name="pheasant-usage-flush", daemon=True).start()

    def _background(self) -> None:
        try:
            self.flush()
        finally:
            with self._lock:
                self._flushing = False

    def _requeue(self, rows: dict[Key, Totals]) -> None:
        with self._lock:
            for key, totals in rows.items():
                held = self._rows.setdefault(key, Totals())
                held.requests += totals.requests
                held.errors += totals.errors
                held.input_tokens += totals.input_tokens
                held.output_tokens += totals.output_tokens
                held.cached_input_tokens += totals.cached_input_tokens
                held.reasoning_tokens += totals.reasoning_tokens
                held.duration_ms += totals.duration_ms
                held.buckets = [a + b for a, b in zip(held.buckets, totals.buckets, strict=True)]
                held.cost_micros = _add_cost(held.cost_micros, totals.cost_micros)

    def flush(self) -> int:
        with self._lock:
            target, rows = self._target, self._rows
            self._rows = {}
            self._flushed_at = time.monotonic()
            if target is not None and rows:
                self._inflight = rows
        if target is None or not rows:
            return 0
        from pheasant.persistence import usage_ledger
        from pheasant.telemetry.spend import GUARD

        price_of = GUARD.price_of
        mirror = self._open_mirror()
        try:
            if mirror is not None:
                try:
                    usage_ledger.add(mirror, target[1], rows, price_of)
                    self._mirror_failing = False
                except Exception as exc:  # noqa: BLE001 - the region's own ledger still gets them
                    level = logging.DEBUG if self._mirror_failing else logging.WARNING
                    self._mirror_failing = True
                    logger.log(
                        level,
                        "usage totals could not be mirrored to the fleet directory; the "
                        "region's own ledger is unaffected: %s",
                        exc,
                    )
            try:
                usage_ledger.add(target[0], target[1], rows, price_of)
                self.sample_stored(target[0], target[1])
            except Exception as exc:  # noqa: BLE001 - counting must never fail a request
                unwritten = getattr(exc, "remaining", rows)
                self._requeue(unwritten)
                logger.warning(
                    "usage totals could not be written (%s); %d row(s) kept for the next flush",
                    type(getattr(exc, "cause", exc)).__name__,
                    len(unwritten),
                )
                return len(rows) - len(unwritten)
            return len(rows)
        finally:
            from pheasant.telemetry.spend import GUARD

            GUARD.forget()
            with self._lock:
                self._inflight = {}


METER = Meter()
