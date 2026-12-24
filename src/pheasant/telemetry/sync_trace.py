from __future__ import annotations

import contextvars
import json
import logging
import os
import secrets
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from typing import Any

logger = logging.getLogger(__name__)

CHILD_ENV = "PHEASANT_SYNC_CHILD"
ROLE_ENV = "PHEASANT_ROLE"
SPAN_TYPE = "otel.span"
BEAT_SECONDS = 5.0

_CURRENT: contextvars.ContextVar[SyncTrace | None] = contextvars.ContextVar(
    "pheasant_sync_trace", default=None
)
_WRITE_LOCK = threading.Lock()


class SyncTrace:
    def __init__(self, source_name: str, mode: str, *, role: str | None = None) -> None:
        from pheasant.telemetry.interactions import current_trace

        ambient = current_trace()
        self.trace_id = ambient[0] if ambient else secrets.token_hex(16)
        self.parent_span_id = ambient[1] if ambient else None
        self.span_id = secrets.token_hex(8)
        self.source_name = source_name
        self.mode = mode
        self.role = role or os.environ.get(ROLE_ENV) or None
        self.start = time.time()
        self._lock = threading.Lock()
        self._phase: str | None = None
        self._phase_start = self.start
        self._stages: list[tuple[str, float, float]] = []
        self._measures: dict[str, float] = {}
        self._again: Callable[[], None] | None = None
        self.active = time.monotonic()
        self._token: contextvars.Token | None = None
        self._otel_token: Any = None
        from pheasant.telemetry.interactions import current_trace_flags

        self.trace_flags = current_trace_flags()

    def __enter__(self) -> SyncTrace:
        self._token = _CURRENT.set(self)
        from pheasant.telemetry.interactions import TRACING

        if TRACING.enabled:
            from opentelemetry import context, trace

            self._otel_token = context.attach(
                trace.set_span_in_context(
                    trace.NonRecordingSpan(
                        trace.SpanContext(
                            int(self.trace_id, 16),
                            int(self.span_id, 16),
                            False,
                            trace.TraceFlags(self.trace_flags),
                        )
                    )
                )
            )
        return self

    def __exit__(self, *_exc: Any) -> None:
        if self._otel_token is not None:
            from opentelemetry import context

            context.detach(self._otel_token)
            self._otel_token = None
        if self._token is not None:
            _CURRENT.reset(self._token)
            self._token = None

    def phase(self, name: str) -> None:
        with self._lock:
            if not name or name == self._phase:
                return
            now = time.time()
            if self._phase is not None:
                self._stages.append((self._phase, self._phase_start, now))
            self._phase, self._phase_start = name, now

    def measure(self, name: str, seconds: float) -> None:
        with self._lock:
            self._measures[name] = round(self._measures.get(name, 0.0) + seconds, 3)

    def stage_seconds(self) -> list[list[Any]]:
        now = time.time()
        with self._lock:
            stages = [*self._stages]
            if self._phase is not None:
                stages.append((self._phase, self._phase_start, now))
        seconds: dict[str, float] = {}
        for name, start, stop in stages:
            seconds[name] = round(seconds.get(name, 0.0) + (stop - start), 3)
        return [[name, value] for name, value in seconds.items()]

    def hook(self, forward: Any) -> Any:
        from pheasant.sync.engine import _hook_accepts_meta

        wants_meta = forward is not None and _hook_accepts_meta(forward)

        def traced(
            phase: str, current: int = 0, total: Any = None, detail: str = "", meta: Any = None
        ) -> None:
            self.phase(phase)
            self.active = time.monotonic()
            if forward is None:
                return
            values = (phase, current, total, detail, *((meta or {},) if wants_meta else ()))
            self._again = partial(forward, *values)
            forward(*values)

        return traced

    def beat(self) -> None:
        now = time.monotonic()
        if now - self.active < BEAT_SECONDS:
            return
        self.active = now
        if self._again is not None:
            try:
                self._again()
            except Exception:  # noqa: BLE001 - progress is never load-bearing
                logger.debug("progress beat failed for %s", self.source_name, exc_info=True)

    def finish(
        self, status: str, attributes: dict[str, Any], error: str | None = None
    ) -> list[dict[str, Any]]:
        end = time.time()
        with self._lock:
            if self._phase is not None:
                self._stages.append((self._phase, self._phase_start, end))
                self._phase = None
            stages = list(self._stages)
            measures = dict(self._measures)
        failed = status in ("failed", "timeout", "limit_exceeded") or error is not None
        run = _span(
            name="pheasant.sync",
            trace_id=self.trace_id,
            span_id=self.span_id,
            parent=self.parent_span_id,
            start=self.start,
            end=end,
            ok=not failed,
            message=error,
            role=self.role,
            attributes={
                "pheasant.source": self.source_name,
                "pheasant.sync.mode": self.mode,
                "pheasant.sync.status": status,
                **{f"pheasant.sync.{k}": v for k, v in attributes.items() if v is not None},
                **{f"pheasant.sync.{k}": v for k, v in measures.items()},
            },
        )
        run["trace_flags"] = self.trace_flags
        spans = [run]
        for name, start, stop in stages:
            spans.append(
                _span(
                    name=f"pheasant.sync.{name}",
                    trace_id=self.trace_id,
                    span_id=secrets.token_hex(8),
                    parent=self.span_id,
                    start=start,
                    end=stop,
                    ok=True,
                    message=None,
                    role=self.role,
                    attributes={"pheasant.source": self.source_name, "pheasant.sync.stage": name},
                )
            )
        for span in spans:
            span["trace_flags"] = self.trace_flags
        return spans


def traced(source_name: str, mode: str, on_progress: Any, run: Any) -> Any:
    if current() is not None:
        return run(on_progress)
    trace = SyncTrace(source_name, mode)
    with trace:
        try:
            result = run(trace.hook(on_progress))
        except Exception as exc:
            emit(trace.finish("failed", {}, error=str(exc)[:500]))
            raise
    details = result.details
    spans = trace.finish(
        result.status,
        {
            "fetched": details.get("fetched"),
            "indexed": result.indexed_artifacts,
            "unchanged": result.skipped_artifacts,
            "removed": details.get("removed_artifacts"),
            "unreadable": details.get("unreadable_items"),
            "readable_percent": details.get("readable_percent"),
        },
    )
    details["trace_id"] = trace.trace_id
    if os.environ.get(CHILD_ENV):
        details["otel_spans"] = spans
    else:
        emit(spans)
    return result


@contextmanager
def timed(name: str) -> Iterator[None]:
    started = time.monotonic()
    try:
        yield
    finally:
        if (trace := _CURRENT.get()) is not None:
            trace.measure(name, time.monotonic() - started)


def beat() -> None:
    if (trace := _CURRENT.get()) is not None:
        trace.beat()


def current() -> SyncTrace | None:
    return _CURRENT.get()


def emit(spans: list[dict[str, Any]]) -> None:
    if not spans or os.environ.get(CHILD_ENV):
        return
    lines = "".join(json.dumps(span, separators=(",", ":"), default=str) + "\n" for span in spans)
    with _WRITE_LOCK:
        try:
            sys.stdout.write(lines)
            sys.stdout.flush()
        except (OSError, ValueError):
            pass
    _export(spans)


def _span(
    *,
    name: str,
    trace_id: str,
    span_id: str,
    parent: str | None,
    start: float,
    end: float,
    ok: bool,
    message: str | None,
    role: str | None,
    attributes: dict[str, Any],
) -> dict[str, Any]:
    return {
        "type": SPAN_TYPE,
        "name": name,
        "kind": "INTERNAL",
        "trace_id": trace_id,
        "span_id": span_id,
        "parent_span_id": parent,
        "start_time": _iso(start),
        "end_time": _iso(end),
        "duration_ms": round((end - start) * 1000, 1),
        "status": {"code": "OK" if ok else "ERROR", **({"message": message} if message else {})},
        "resource": {
            "service.name": "pheasant",
            "service.instance.id": socket.gethostname(),
            **({"pheasant.role": role} if role else {}),
        },
        "attributes": attributes,
    }


def _export(spans: list[dict[str, Any]]) -> None:
    try:
        from pheasant.telemetry.interactions import TRACING

        for span in spans:
            TRACING.export_span(span)
    except Exception:  # noqa: BLE001 - export is a mirror, never a failure
        logger.debug("OTLP export of a sync trace failed", exc_info=True)


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _ns(iso: str) -> int:
    return int(
        datetime.strptime(iso, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC).timestamp() * 1e9
    )
