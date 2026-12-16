"""Metering: what a region spent and did, counted where it happens.

The operator of a hosted region has to answer four questions that nothing
else here answers durably: how many tokens each model was sent and wrote, who
caused them, how much the region is used, and how long an answer takes. The
interaction ledger holds a row per call for a week; the Prometheus counters
hold nothing per person and nothing across a restart. This keeps **daily
totals** (`persistence/usage_ledger.py`, table ``usage_daily``), which are
small enough to keep for years and are what a monthly statement is made of.

Two kinds of thing are counted:

* a **model call** -- every reported chat, judgement and embedding request,
  at the one place each wire reads its provider's ``usage`` -- by model, with
  input, cached-input, output and reasoning tokens as the provider billed them;
* an **operation** -- an answer or a search, with its duration in a fixed
  histogram, so a percentile can be read back from sums.

Each is attributed to whoever is calling (the verified identity, when there is
one) and added to an in-memory total. **Nothing here writes on the request
path**: totals are flushed in one additive upsert at most every
:data:`FLUSH_SECONDS`, from a short-lived thread, on shutdown, and before a
read. A process that dies loses at most that interval, which is the trade the
observation plane already makes and says so.

Off unless ``observability.usage`` is set: a process that never calls
:meth:`Meter.bind` returns from every ``record`` at its first line.
"""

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

logger = logging.getLogger(__name__)

#: Upper bounds of the latency histogram, in milliseconds; one more bucket
#: holds everything slower. Fixed, because sums of counts are only meaningful
#: across days and replicas when every one of them cut at the same places.
BUCKETS_MS = (250, 500, 1000, 2000, 4000, 8000, 16000, 32000, 64000)
FLUSH_SECONDS = 30.0
#: Kinds of row. Public vocabulary: they are stored, so added to, not renamed.
CHAT, DECISION, EMBEDDING, ANSWER, SEARCH = "chat", "decision", "embedding", "answer", "search"
MODEL_KINDS = (CHAT, DECISION, EMBEDDING)

_CHANNEL: ContextVar[str] = ContextVar("pheasant_usage_channel", default="")
Key = tuple[str, str, str, str, str, str]  # day, kind, model, tenant, principal, channel


@contextmanager
def channel(name: str | None):
    """Attribute what happens inside to a surface (``api``, ``mcp``)."""

    token = _CHANNEL.set(str(name or ""))
    try:
        yield
    finally:
        _CHANNEL.reset(token)


def enter_channel(name: str | None) -> Any:
    """:func:`channel` for a caller that already has a ``try``/``finally``."""

    return _CHANNEL.set(str(name or ""))


def leave_channel(token: Any) -> None:
    _CHANNEL.reset(token)


def current_channel() -> str:
    """The surface what happens now is attributed to; ``""`` when none was set."""

    return _CHANNEL.get()


class RowUsage:
    """What the call one ledger row describes did, as the meter counted it.

    Opened by ``telemetry.interactions.observe`` (and its job and stream
    children) for exactly the length of the row's call, so the row can carry
    the answers and searches the meter counted, the models it called and what
    they cost -- priced by the same arithmetic as the totals, so the sum of a
    window's rows is the Usage tab's total for the calls that had a row.

    One per row, never nested: a job started by a tool call gets its own, so
    a model call is counted on exactly one row and a sum over rows counts it
    once. Counts even while the meter is unbound (cost is then unknown), so a
    row says it answered a question whether or not usage is metered.
    """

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
        """``{models, tokens, cost}`` for a row's attributes; empty when nothing was called."""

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
                    # Named, so a row's cost is never read as complete when a
                    # model it called has no price.
                    "unpriced_models": sorted(self.unpriced),
                },
            }


_ROW: ContextVar[RowUsage | None] = ContextVar("pheasant_row_usage", default=None)


@contextmanager
def row_usage(name: str | None = None):
    """Count what the block does onto one ledger row (:class:`RowUsage`).

    With ``name``, the meter channel is set for the block too: a row's
    channel and its surface are set in one place, so they cannot disagree.
    """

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
    #: What these calls cost when they were made, in millionths of the
    #: catalog's currency; ``None`` while none of them had a price.
    cost_micros: int | None = None


def _add_cost(held: int | None, more: int | None) -> int | None:
    return held if more is None else (held or 0) + more


class CostTally:
    """What the model calls made inside one :func:`tally` block cost.

    Priced by the meter exactly as the ledger prices them (the catalog's price,
    or an operator's override, at the moment of the call), so a run's cost and
    the Usage tab's total are the same arithmetic. Thread-safe: a pool that
    copies the caller's context (``contextvars.copy_context``) adds to the same
    tally. Counts nothing while the meter is unbound (usage metering off).
    """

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


#: Every tally open in this context, outermost first: nested blocks (a research
#: run asking a deep-research question) each count the calls made inside them.
_TALLIES: ContextVar[tuple[CostTally, ...]] = ContextVar("pheasant_cost_tallies", default=())


@contextmanager
def tally():
    """Count what the model calls made inside the block cost (see :class:`CostTally`)."""

    counting = CostTally()
    token = _TALLIES.set((*_TALLIES.get(), counting))
    try:
        yield counting
    finally:
        _TALLIES.reset(token)


def bucket_of(milliseconds: float) -> int:
    for index, bound in enumerate(BUCKETS_MS):
        if milliseconds <= bound:
            return index
    return len(BUCKETS_MS)


def _int(value: Any) -> int:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else 0


def _channel_for(kind: str) -> str:
    """The channel a row is keyed by; ``unattributed`` (counted) when none was set.

    Every surface that opens a ledger row sets the channel there
    (``interactions.observe``), and every background worker sets its own. A
    call that reaches the meter with none is a thread started without its
    caller's context: keyed apart and counted, so it is visible rather than
    folded into whichever surface a reader guesses.
    """

    name = _CHANNEL.get()
    if name:
        return name
    from pheasant.telemetry.metrics import REGISTRY
    from pheasant.telemetry.surface import UNATTRIBUTED

    REGISTRY.inc("pheasant_usage_unattributed_total", kind=kind)
    return UNATTRIBUTED


class Meter:
    """One per process. Thread-safe; cheap when nothing is bound."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[Key, Totals] = {}
        #: Rows a flush has taken but not yet written: still counted by the
        #: spend guard, which would otherwise see them in neither place.
        self._inflight: dict[Key, Totals] = {}
        self._target: tuple[Any, str] | None = None
        #: A second ledger the same totals are added to: a fleet's directory,
        #: so the operator reads every knowledge base in one place.
        self._mirror: Any = None
        self._flushed_at = time.monotonic()
        self._flushing = False

    @property
    def bound(self) -> bool:
        return self._target is not None

    def bind(self, state: Any, kb_id: str, mirror: Any = None) -> None:
        """Start metering into ``state``. What was pending goes where it was counted."""

        if self._target is not None and self._target[0] is not state:
            self.flush()
        with self._lock:
            self._target = (state, str(kb_id))
            self._mirror = mirror

    def bind_for(self, config: Any, state: Any) -> None:
        """:meth:`bind` when ``observability.usage`` is on, mirrored into the
        fleet directory when this stack is part of one. Binds the kill switch
        and spend limit (``telemetry/spend.py``) too, whatever is metered."""

        from pheasant.telemetry.spend import GUARD

        GUARD.bind(config, state)
        if not config.observability.usage:
            return
        mirror = None
        try:
            from pheasant.persistence import fleet_store

            mirror = fleet_store.open_store(config)
        except Exception:  # noqa: BLE001 - a directory that is down costs the mirror only
            logger.debug("fleet directory unavailable for usage mirroring", exc_info=True)
        self.bind(state, config.knowledge_base_id, mirror)

    def unbind(self, state: Any = None) -> None:
        """Stop metering (flushing first); with ``state``, only if it is the target."""

        if self._target is None or (state is not None and self._target[0] is not state):
            return
        self.flush()
        with self._lock:
            self._target = None
            self._mirror = None
            self._rows.clear()
            self._inflight = {}

    def _key(self, kind: str, model: str) -> Key:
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
        )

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
        """Count one reported provider call.

        ``cached_included`` says the provider's input figure already contains
        its cached tokens (OpenAI's wire); stored input is always the part
        that was *not* served from cache, so one price applies to it.
        """

        cached = _int(cached_input_tokens)
        fresh = max(0, _int(input_tokens) - (cached if cached_included else 0))
        written = _int(output_tokens)
        row = _ROW.get()
        if self._target is None:
            if row is not None:
                row.add_call(kind, model, None, fresh, written, cached)
            return
        from pheasant.telemetry.spend import GUARD

        # Priced now, with the price in force now: a price changed later
        # applies to later calls only.
        spent = GUARD.call_micros(model, fresh, written, cached)
        from pheasant.telemetry import answer_spend

        answer_spend.record(spent, model)  # a deep answer's own limit, if one is open
        for counting in _TALLIES.get():  # a research run's or GTM step's own cost
            counting.add(model, spent, fresh, written)
        if row is not None:  # the ledger row this call belongs to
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

    def pending_model_rows(self, since_day: str) -> list[dict[str, Any]]:
        """This process's model calls not yet written to the ledger, from ``since_day``.

        What the spend guard adds to the ledger's total so a process sees its
        own spend at once rather than a flush later.
        """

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
            if key[1] in MODEL_KINDS and key[0] >= since_day
        ]

    @contextmanager
    def timed(self, name: str) -> Iterator[None]:
        """Count the block as one `name` operation, failed if it raises."""
        began, ok = time.perf_counter(), False
        try:
            yield
            ok = True
        finally:
            self.operation(name, time.perf_counter() - began, ok=ok)

    def operation(self, name: str, seconds: float, *, ok: bool = True) -> None:
        """Count one answer or search and where its duration falls."""

        row = _ROW.get()
        if row is not None:
            # The same event the totals count, on the row it happened in: one
            # definition of "a question" for the meter and the ledger.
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
        """Put rows a flush could not write back into what is pending."""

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
        """Write what is pending as one additive upsert; rows written."""

        with self._lock:
            target, mirror, rows = self._target, self._mirror, self._rows
            self._rows = {}
            self._flushed_at = time.monotonic()
            if target is not None and rows:
                self._inflight = rows
        if target is None or not rows:
            return 0
        from pheasant.persistence import usage_ledger
        from pheasant.telemetry.spend import GUARD

        # The price in force now, for tokens a row held before costs were
        # stored; each call's own cost was fixed when it was made.
        price_of = GUARD.price_of
        try:
            if mirror is not None:
                try:
                    usage_ledger.add(mirror, target[1], rows, price_of)
                except Exception:  # noqa: BLE001 - the region's own ledger still gets them
                    logger.debug("usage totals could not be mirrored to the fleet directory")
            try:
                usage_ledger.add(target[0], target[1], rows, price_of)
            except Exception as exc:  # noqa: BLE001 - counting must never fail a request
                # Kept for the next flush rather than dropped: these totals are
                # what the spend limit is read from, so a database that was
                # briefly unreachable must not make spend disappear. Only the
                # rows not yet written, so a retry adds each exactly once.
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
            # The ledger now holds them: the spend guard reads it afresh rather
            # than from a total cached before the write.
            from pheasant.telemetry.spend import GUARD

            GUARD.forget()
            with self._lock:
                self._inflight = {}


#: The process's meter. Module-level like `metrics.REGISTRY`, for the same
#: reason: the wires that report usage know nothing about apps or engines.
METER = Meter()
