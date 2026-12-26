from __future__ import annotations

import contextvars
import json
import logging
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from hashlib import blake2b
from pathlib import Path
from typing import Any, Protocol

from pheasant.telemetry import usage as _metering
from pheasant.telemetry.metrics import REGISTRY
from pheasant.telemetry.row_settle import settle
from pheasant.telemetry.surface import Surface
from pheasant.telemetry.surface import declared as _declared
from pheasant.telemetry.surface import parse as _parse_surface
from pheasant.telemetry.tracing import Tracing as _Tracing
from pheasant.telemetry.tracing import parse_headers as _parse_headers  # noqa: F401

logger = logging.getLogger(__name__)

INTERACTION_SCHEMA_VERSION = 1

COLUMNS: tuple[str, ...] = (
    "id",
    "kb_id",
    "trace_id",
    "span_id",
    "parent_span_id",
    "modality",
    "operation",
    "principal",
    "session_id",
    "client_id",
    "started_at",
    "duration_ms",
    "status",
    "query_text",
    "answer_text",
    "criteria_json",
    "result_ids_json",
    "result_paths_json",
    "result_count",
    "top_score",
    "attributes_json",
    "schema_version",
)

INSERT_SQL = (
    f"INSERT INTO interaction_events({','.join(COLUMNS)}) "
    f"VALUES({','.join('?' for _ in COLUMNS)}) "
    "ON CONFLICT (id) DO NOTHING"
)


Modality = Surface


VALID_STATUS = ("ok", "error", "shed")

_TRACEPARENT_RE = re.compile(
    r"^[0-9a-f]{2}-(?P<trace>[0-9a-f]{32})-(?P<span>[0-9a-f]{16})-[0-9a-f]{2}$"
)

_ALL_ZERO_TRACE = "0" * 32
_ALL_ZERO_SPAN = "0" * 16


def new_trace_id() -> str:
    return secrets.token_hex(16)


def new_span_id() -> str:
    return secrets.token_hex(8)


def parse_traceparent(header: str | None) -> tuple[str, str] | None:
    if not header:
        return None
    match = _TRACEPARENT_RE.match(header.strip().lower())
    if match is None:
        return None
    trace, span = match.group("trace"), match.group("span")
    if trace == _ALL_ZERO_TRACE or span == _ALL_ZERO_SPAN:
        return None
    return trace, span


_CURRENT_TRACE: contextvars.ContextVar[tuple[str, str] | None] = contextvars.ContextVar(
    "pheasant_current_trace", default=None
)


_CURRENT_EVENT: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "pheasant_current_interaction_event", default=None
)


def current_event() -> Any:
    return _CURRENT_EVENT.get()


def current_modality() -> str | None:
    event = _CURRENT_EVENT.get()
    modality = getattr(event, "modality", None) if event is not None else None
    return str(modality) if modality else None


def annotate_current(key: str, value: Any) -> bool:
    event = _CURRENT_EVENT.get()
    if event is None:
        return False
    if late_annotation(event):
        return False
    try:
        event.attributes[key] = value
    except Exception:  # noqa: BLE001 - annotation must never fail a call
        return False
    return True


def late_annotation(event: Any) -> bool:
    if event is None or not getattr(event, "handed_over", False):
        return False
    REGISTRY.inc("pheasant_interaction_late_annotation_total")
    return True


def current_trace() -> tuple[str, str] | None:
    if TRACING.enabled:
        active = TRACING.current_ids()
        if active:
            return active
    from pheasant.telemetry.sync_trace import current

    sync = current()
    if sync is not None:
        return sync.trace_id, sync.span_id
    return _CURRENT_TRACE.get()


_CURRENT_FLAGS: contextvars.ContextVar[int] = contextvars.ContextVar(
    "pheasant_trace_flags", default=1
)

_CURRENT_ROUTE: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "pheasant_route", default=None
)


def name_route(route: str | None) -> None:
    if route:
        _CURRENT_ROUTE.set(str(route))


def current_trace_flags() -> int:
    if TRACING.enabled:
        from opentelemetry import trace

        context = trace.get_current_span().get_span_context()
        if context.is_valid:
            return int(context.trace_flags)
    return _CURRENT_FLAGS.get()


def traceparent_header(sampled: bool | None = None) -> str | None:
    trace = current_trace()
    if trace is None:
        return None
    trace_id, span_id = trace
    if sampled is None:
        sampled = bool(current_trace_flags() & 1)
    return f"00-{trace_id}-{span_id}-{'01' if sampled else '00'}"


def inject_traceparent(headers: dict[str, str]) -> dict[str, str]:
    header = traceparent_header()
    if header:
        headers["traceparent"] = header
    return headers


@contextmanager
def adopt_trace(traceparent: str | None) -> Iterator[None]:
    parsed = parse_traceparent(traceparent)
    if parsed is None:
        yield
        return
    trace_id, span_id = parsed
    token = _CURRENT_TRACE.set((trace_id, span_id))
    flags = _CURRENT_FLAGS.set(int(traceparent.strip()[-2:], 16))
    try:
        yield
    finally:
        _CURRENT_TRACE.reset(token)
        _CURRENT_FLAGS.reset(flags)


def event_id(trace_id: str, span_id: str) -> str:
    return blake2b(f"{trace_id}|{span_id}".encode(), digest_size=16).hexdigest()


def utc_now() -> datetime:
    return datetime.now(UTC)


def _iso(instant: datetime) -> str:
    return instant.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class InteractionContext:
    modality: Modality = Modality.UI
    principal: str | None = None
    session_id: str | None = None
    client_id: str | None = None
    trace_id: str = ""
    span_id: str = ""
    parent_span_id: str | None = None
    trace_flags: int = 1
    declared_modality: str | None = None

    @classmethod
    def create(
        cls,
        modality: Modality | str = Modality.UI,
        *,
        principal: str | None = None,
        session_id: str | None = None,
        client_id: str | None = None,
        traceparent: str | None = None,
        declared_modality: str | None = None,
    ) -> InteractionContext:
        inbound = parse_traceparent(traceparent)
        trace_id, parent = inbound if inbound else (new_trace_id(), None)
        resolved = _parse_surface(modality)
        if resolved is None:
            declared_modality = declared_modality or _declared(modality)
            resolved = Surface.API
        return cls(
            modality=resolved,
            principal=principal or None,
            session_id=session_id or None,
            client_id=client_id or None,
            trace_id=trace_id,
            span_id=new_span_id(),
            parent_span_id=parent,
            trace_flags=int(traceparent.strip()[-2:], 16) if inbound else 1,
            declared_modality=declared_modality or None,
        )


@dataclass
class InteractionEvent:
    kb_id: str
    operation: str
    modality: str = Modality.UI.value
    principal: str | None = None
    session_id: str | None = None
    client_id: str | None = None
    trace_id: str = ""
    span_id: str = ""
    parent_span_id: str | None = None
    started_at: str = ""
    duration_ms: float | None = None
    status: str = "ok"
    query_text: str | None = None
    answer_text: str | None = None
    criteria: dict[str, Any] | None = None
    result_ids: list[str] = field(default_factory=list)
    result_paths: list[str] = field(default_factory=list)
    result_count: int | None = None
    top_score: float | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    schema_version: int = INTERACTION_SCHEMA_VERSION

    @property
    def id(self) -> str:
        return event_id(self.trace_id, self.span_id)

    @property
    def is_writable(self) -> bool:
        return all(
            isinstance(value, str) and value
            for value in (
                self.kb_id,
                self.operation,
                self.trace_id,
                self.span_id,
                self.started_at,
                self.status,
                str(self.modality),
            )
        )

    def as_row(self) -> tuple[Any, ...]:
        return (
            self.id,
            self.kb_id,
            self.trace_id,
            self.span_id,
            self.parent_span_id,
            str(self.modality),
            self.operation,
            self.principal,
            self.session_id,
            self.client_id,
            self.started_at,
            self.duration_ms,
            self.status,
            self.query_text,
            self.answer_text,
            json.dumps(self.criteria, sort_keys=True) if self.criteria else None,
            json.dumps(self.result_ids) if self.result_ids else None,
            json.dumps(self.result_paths) if self.result_paths else None,
            self.result_count,
            self.top_score,
            json.dumps(self.attributes, sort_keys=True) if self.attributes else None,
            int(self.schema_version),
        )

    def as_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> InteractionEvent:
        known = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
        known.setdefault("kb_id", "")
        known.setdefault("operation", "")
        return cls(**known)


class InteractionSink(Protocol):
    name: str

    def write(self, events: Sequence[InteractionEvent]) -> int: ...
    def close(self) -> None: ...


class NullSink:
    name = "null"

    def __init__(self, reason: str = "no_sink") -> None:
        self._reason = reason
        self._warned = False

    def write(self, events: Sequence[InteractionEvent]) -> int:
        if not self._warned and events:
            logger.warning(
                "Interaction observation is enabled but nothing here can persist it "
                "(%s). Events are being dropped. In a fleet, either run PostgreSQL "
                "so every replica can write, enable observability.interactions."
                "queue, or set observability.interactions.spool_path.",
                self._reason,
            )
            self._warned = True
        _dropped(self._reason, len(events))
        return 0

    def close(self) -> None:
        return None


class StateSink:
    name = "state"

    def __init__(self, state: Any) -> None:
        self._state = state

    def write(self, events: Sequence[InteractionEvent]) -> int:
        if not events:
            return 0
        rows = [event.as_row() for event in events]
        with self._state.conn:
            for row in rows:
                self._state.conn.execute(INSERT_SQL, row)
        return len(rows)

    def close(self) -> None:
        return None


class QueueSink:
    name = "queue"

    def __init__(self, queue: Any, *, kb_id: str, max_depth: int = 0) -> None:
        self._queue = queue
        self._kb_id = kb_id
        self._max_depth = max_depth

    def _over_depth(self) -> bool:
        if self._max_depth <= 0:
            return False
        try:
            depth = self._queue.depth() or {}
        except Exception:  # noqa: BLE001 - depth is advisory, never load-bearing
            return False
        pending = int(depth.get("pending", 0)) + int(depth.get("inflight", 0))
        return pending >= self._max_depth

    def write(self, events: Sequence[InteractionEvent]) -> int:
        if not events:
            return 0
        if self._over_depth():
            _dropped("queue_full", len(events))
            return 0
        payload = {
            "kind": "interactions",
            "kb_id": self._kb_id,
            "events": [event.as_json() for event in events],
        }
        digest = blake2b(
            "|".join(sorted(event.id for event in events)).encode(), digest_size=12
        ).hexdigest()
        self._queue.publish_batch(f"log-{digest}", payload)
        return len(events)

    def close(self) -> None:
        return None


class SpoolSink:
    name = "spool"

    def __init__(self, root: Path, *, owner: str) -> None:
        self._root = Path(root)
        self._owner = re.sub(r"[^A-Za-z0-9_.-]", "-", owner)[:64] or "replica"

    def _path(self, when: datetime) -> Path:
        return self._root / self._owner / f"{when:%Y-%m-%d}.ndjson"

    def write(self, events: Sequence[InteractionEvent]) -> int:
        if not events:
            return 0
        path = self._path(utc_now())
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            for event in events:
                handle.write(json.dumps(event.as_json(), sort_keys=True) + "\n")
        return len(events)

    def close(self) -> None:
        return None


def read_spool(root: Path) -> Iterator[tuple[Path, list[InteractionEvent]]]:
    root = Path(root)
    if not root.is_dir():
        return
    for path in sorted(root.rglob("*.ndjson")):
        events: list[InteractionEvent] = []
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                event = InteractionEvent.from_json(json.loads(line))
            except (ValueError, TypeError):
                continue
            if event.is_writable:
                events.append(event)
        yield path, events


def resolve_sink(
    settings: Any,
    *,
    state: Any = None,
    queue: Any = None,
    kb_id: str = "",
    state_writable: bool = True,
    owner: str = "replica",
) -> InteractionSink:
    if queue is not None:
        return QueueSink(queue, kb_id=kb_id, max_depth=int(getattr(settings, "max_queue_depth", 0)))
    if state is not None and state_writable:
        return StateSink(state)
    spool = getattr(settings, "spool_path", None)
    if spool:
        return SpoolSink(Path(spool), owner=owner)
    return NullSink("state_read_only" if state is not None else "no_state")


def _dropped(reason: str, count: int = 1) -> None:
    if count > 0:
        REGISTRY.inc("pheasant_interaction_events_dropped_total", float(count), reason=reason)


class InteractionBuffer:
    def __init__(
        self,
        sink: InteractionSink,
        *,
        capacity: int = 10_000,
        batch_size: int = 500,
        interval_seconds: float = 5.0,
        max_answer_chars: int | None = None,
        redact_text: bool = False,
        state: Any = None,
    ) -> None:
        self.state = state
        self._sink = sink
        self.max_answer_chars = max_answer_chars
        self.redact_text = bool(redact_text)
        self._capacity = max(1, int(capacity))
        self._batch_size = max(1, int(batch_size))
        self._interval = max(0.1, float(interval_seconds))
        self._events: deque[InteractionEvent] = deque()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def record(self, event: InteractionEvent) -> bool:
        try:
            if self.max_answer_chars is not None:
                cap_answer(event, max_chars=int(self.max_answer_chars))
            private = bool(event.attributes.pop("private_text", False))
            redact(event, enabled=self.redact_text or private)
            if private:
                _drop_steps(event)
                event.attributes.pop("action", None)
            with self._lock:
                overflow = len(self._events) >= self._capacity
                if overflow:
                    self._events.popleft()
                self._events.append(event)
                depth = len(self._events)
                ready = depth >= self._batch_size
            REGISTRY.set("pheasant_interaction_buffer_depth", float(depth))
            REGISTRY.inc(
                "pheasant_interaction_events_total",
                modality=str(event.modality),
                operation=event.operation,
                status=event.status,
            )
            if overflow:
                _dropped("buffer_full")
            if ready:
                self._wake()
            return not overflow
        except Exception:  # noqa: BLE001 - an observation must never fail a request
            _dropped("error")
            return False

    def _drain(self, limit: int) -> list[InteractionEvent]:
        with self._lock:
            batch = [self._events.popleft() for _ in range(min(limit, len(self._events)))]
            depth = len(self._events)
        REGISTRY.set("pheasant_interaction_buffer_depth", float(depth))
        return batch

    def flush(self) -> int:
        written = 0
        while True:
            batch = self._drain(self._batch_size)
            if not batch:
                break
            try:
                written += self._sink.write(batch)
            except Exception:  # noqa: BLE001 - fail-soft by design, see above
                logger.debug("Interaction flush failed; dropping %d events", len(batch))
                _dropped("error", len(batch))
        return written

    def _wake(self) -> None:
        return None

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self.flush()
            except Exception:  # noqa: BLE001 - the flusher must outlive one bad pass
                logger.debug("Interaction flusher pass failed", exc_info=True)

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="pheasant-interactions", daemon=True)
        self._thread.start()

    def stop(self, *, flush: bool = True) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)
        if flush:
            try:
                self.flush()
            except Exception:  # noqa: BLE001
                logger.debug("Final interaction flush failed", exc_info=True)
        self._sink.close()

    @property
    def depth(self) -> int:
        with self._lock:
            return len(self._events)

    @property
    def sink_name(self) -> str:
        return self._sink.name


TRACING = _Tracing()


def configure_tracing(settings: Any) -> bool:
    try:
        return TRACING.configure(settings)
    except Exception:  # noqa: BLE001 - telemetry must never break startup
        TRACING.shutdown()
        logger.warning(
            "Could not configure OTLP tracing; install the [otel] extra "
            "and check the exporter settings",
            exc_info=True,
        )
        return False


_PROCESS_BUFFER: InteractionBuffer | None = None
_PROCESS_LOCK = threading.Lock()


def set_process_buffer(buffer: InteractionBuffer | None) -> None:
    global _PROCESS_BUFFER
    with _PROCESS_LOCK:
        _PROCESS_BUFFER = buffer


def process_buffer() -> InteractionBuffer | None:
    with _PROCESS_LOCK:
        return _PROCESS_BUFFER


@contextmanager
def observe(
    buffer: InteractionBuffer | None,
    context: InteractionContext,
    *,
    kb_id: str,
    operation: str,
) -> Iterator[InteractionEvent]:
    started = utc_now()
    ticked = time.perf_counter()
    event = InteractionEvent(
        kb_id=kb_id,
        operation=operation,
        modality=str(context.modality),
        principal=context.principal,
        session_id=context.session_id,
        client_id=context.client_id,
        trace_id=context.trace_id or new_trace_id(),
        span_id=context.span_id or new_span_id(),
        parent_span_id=context.parent_span_id,
        started_at=_iso(started),
    )
    if context.declared_modality:
        event.attributes["declared_modality"] = context.declared_modality
    token = _CURRENT_TRACE.set((event.trace_id, event.span_id))
    flags_token = _CURRENT_FLAGS.set(context.trace_flags)
    event_token = _CURRENT_EVENT.set(event)
    route_token = _CURRENT_ROUTE.set(None)
    usage_cm = _metering.row_usage(event.modality)
    row_usage = usage_cm.__enter__()
    span_cm = None
    if TRACING.enabled and TRACING.tracer is not None:
        from opentelemetry.trace import SpanKind

        span_cm = TRACING.tracer.start_as_current_span(
            operation,
            context=TRACING.parent_context(context),
            kind=SpanKind.SERVER,
            record_exception=False,
            set_status_on_exception=False,
        )
        sdk_span = span_cm.__enter__()
        if getattr(sdk_span, "parent", None):
            event.parent_span_id = format(sdk_span.parent.span_id, "016x")
        adopted = TRACING.current_ids()
        if adopted is not None:
            event.trace_id, event.span_id = adopted
            _CURRENT_TRACE.reset(token)
            token = _CURRENT_TRACE.set((event.trace_id, event.span_id))
    try:
        yield event
    except Exception:
        event.status = "error"
        raise
    finally:
        event.duration_ms = round((time.perf_counter() - ticked) * 1000.0, 3)
        if event.result_count is None and event.result_ids:
            event.result_count = len(event.result_ids)
        _annotate_organization(event)
        usage_cm.__exit__(None, None, None)
        settle(event, row_usage)
        if span_cm is not None:
            try:
                _annotate_span(event)
                span_cm.__exit__(None, None, None)
            except Exception:  # noqa: BLE001 - a span must not break a request
                logger.debug("Span exit failed", exc_info=True)
        _CURRENT_TRACE.reset(token)
        _CURRENT_EVENT.reset(event_token)
        _CURRENT_FLAGS.reset(flags_token)
        _CURRENT_ROUTE.reset(route_token)
        event.handed_over = True
        if buffer is not None and not getattr(event, "discard", False):
            buffer.record(event)


def note_internal_hop(operation: str, status: int | None, duration_ms: float) -> None:
    event = _CURRENT_EVENT.get()
    if event is None or getattr(event, "handed_over", False):
        return
    try:
        hops = event.attributes.setdefault("internal_hops", {})
        entry = hops.setdefault(
            str(operation)[:80],
            {"count": 0, "errors": 0, "total_ms": 0.0, "max_ms": 0.0, "status_codes": {}},
        )
        entry["count"] += 1
        code = str(status) if status is not None else "none"
        entry["status_codes"][code] = entry["status_codes"].get(code, 0) + 1
        if status is None or status >= 500:
            entry["errors"] += 1
        entry["total_ms"] = round(entry["total_ms"] + float(duration_ms), 3)
        entry["max_ms"] = round(max(entry["max_ms"], float(duration_ms)), 3)
    except Exception:  # noqa: BLE001 - observation must never fail a call
        return


def _annotate_organization(event: InteractionEvent) -> None:
    if "tenant_id" in event.attributes:
        return
    try:
        from pheasant.security.identity import current_identity

        identity = current_identity()
        person = identity is not None and identity.is_person
        event.attributes["tenant_id"] = (identity.tenant_id if person else "") or ""
    except Exception:  # noqa: BLE001 - observation must never fail a call
        return


def _annotate_span(event: InteractionEvent) -> None:
    from opentelemetry import trace as ot_trace

    span = ot_trace.get_current_span()
    if not span.is_recording():
        return
    span.set_attribute("pheasant.kb", event.kb_id)
    span.set_attribute("pheasant.modality", str(event.modality))
    span.set_attribute("pheasant.operation", event.operation)
    if "http_status" in event.attributes:
        span.set_attribute("http.response.status_code", event.attributes["http_status"])
    if "method" in event.attributes:
        route = _CURRENT_ROUTE.get() or event.operation
        span.set_attribute("http.request.method", event.attributes["method"])
        span.set_attribute("http.route", route)
        span.update_name(f"{event.attributes['method']} {route}")
    if event.result_count is not None:
        span.set_attribute("pheasant.result_count", int(event.result_count))
    for key in ("chat_model", "decision_model"):
        if event.attributes.get(key):
            span.set_attribute(f"pheasant.{key}", str(event.attributes[key]))
    if event.status != "ok":
        span.set_status(ot_trace.Status(ot_trace.StatusCode.ERROR, event.status))


def _drop_steps(event: InteractionEvent) -> None:
    kept = {k: v for k, v in event.attributes.items() if k not in ("steps", "action", "error")}
    if isinstance(kept.get("answer"), dict):
        kept["answer"] = {k: v for k, v in kept["answer"].items() if k != "steps"}
    event.attributes = kept
    event.criteria = {}
    event.result_paths = []


def redact(event: InteractionEvent, *, enabled: bool) -> InteractionEvent:
    if enabled and (event.query_text is not None or event.answer_text is not None):
        event.query_text = None
        event.answer_text = None
        event.attributes = {**event.attributes, "text_redacted": True}
    return event


def cap_answer(event: InteractionEvent, *, max_chars: int) -> InteractionEvent:
    if event.answer_text is None:
        return event
    if max_chars <= 0:
        event.answer_text = None
        return event
    if len(event.answer_text) > max_chars:
        event.answer_text = event.answer_text[:max_chars]
        event.attributes = {**event.attributes, "answer_truncated": True}
    return event


MAX_RESULTS_RECORDED = 50


def child_event(parent: InteractionEvent, operation: str) -> InteractionEvent:
    child = InteractionEvent(
        kb_id=parent.kb_id,
        operation=operation,
        modality=parent.modality,
        principal=parent.principal,
        session_id=parent.session_id,
        client_id=parent.client_id,
        trace_id=parent.trace_id,
        span_id=new_span_id(),
        parent_span_id=parent.span_id,
        started_at=_iso(utc_now()),
    )
    for name in ("tenant_id", "private_text"):
        if name in parent.attributes:
            child.attributes[name] = parent.attributes[name]
    return child


def extract_results(payload: Any) -> tuple[list[str], list[str], float | None, int]:
    if not isinstance(payload, dict):
        return [], [], None, 0
    items = payload.get("results") or payload.get("files") or payload.get("citations")
    if not isinstance(items, list):
        return [], [], None, 0

    ids: list[str] = []
    paths: list[str] = []
    scores: list[float] = []
    for item in items[:MAX_RESULTS_RECORDED]:
        if isinstance(item, str):
            paths.append(item)
            continue
        if not isinstance(item, dict):
            continue
        identifier = item.get("node_id") or item.get("chunk_id") or item.get("stable_id")
        if identifier:
            ids.append(str(identifier))
        path = item.get("relative_path") or item.get("path")
        if path:
            paths.append(str(path))
        score = item.get("score")
        if isinstance(score, (int, float)):
            scores.append(float(score))
    return ids, paths, (max(scores) if scores else None), len(items)


def events_from_batch(payload: dict[str, Any]) -> list[InteractionEvent]:
    out: list[InteractionEvent] = []
    malformed = 0
    for raw in payload.get("events") or []:
        if not isinstance(raw, dict):
            malformed += 1
            continue
        try:
            event = InteractionEvent.from_json(raw)
        except (TypeError, ValueError):
            malformed += 1
            continue
        if event.is_writable:
            out.append(event)
        else:
            malformed += 1
    _dropped("malformed", malformed)
    return out


def rows_for(events: Iterable[InteractionEvent]) -> list[tuple[Any, ...]]:
    return [event.as_row() for event in events]
