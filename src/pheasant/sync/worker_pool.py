from __future__ import annotations

import json
import logging
import random
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from pheasant import cancel_scope
from pheasant.sync.remote_worker import (
    IncompatibleResult,
    ParsedArtifact,
    RemoteWorkerError,
    parsed_from_wire,
)

logger = logging.getLogger(__name__)

FAILURE_THRESHOLD = 3

BREAKER_RESET_SECONDS = 30.0

MAX_ATTEMPTS = 4

BACKOFF_BASE_SECONDS = 0.25
BACKOFF_MAX_SECONDS = 8.0

RETRY_AFTER_MAX_SECONDS = 30.0

POOL_SIZE = 16


class AllWorkersFailed(RemoteWorkerError):
    def __init__(self, reasons: dict[str, str]) -> None:
        detail = "; ".join(f"{url}: {reason}" for url, reason in reasons.items()) or "no endpoints"
        super().__init__(f"every remote preparation worker failed ({detail})")
        self.reasons = dict(reasons)


class TaskRejected(RemoteWorkerError): ...


def redact_endpoint(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if not parts.netloc or "@" not in parts.netloc:
        return url
    host = parts.netloc.rsplit("@", 1)[1]
    return urlunsplit((parts.scheme, host, parts.path, parts.query, parts.fragment))


@dataclass
class _Breaker:
    failures: int = 0
    opened_at: float = 0.0
    probing: bool = False

    def available(self, now: float) -> bool:
        if self.failures < FAILURE_THRESHOLD:
            return True
        if self.probing:
            return False
        return now - self.opened_at >= BREAKER_RESET_SECONDS

    @property
    def tripped(self) -> bool:
        return self.failures >= FAILURE_THRESHOLD


@dataclass
class _Endpoint:
    url: str
    breaker: _Breaker = field(default_factory=_Breaker)
    idle: deque[Any] = field(default_factory=deque)
    successes: int = 0
    failures: int = 0

    @property
    def label(self) -> str:
        return redact_endpoint(self.url)


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None
    if seconds < 0:
        return None
    return min(seconds, RETRY_AFTER_MAX_SECONDS)


def _backoff(attempt: int, retry_after: float | None) -> float:
    if retry_after is not None:
        return retry_after
    window = min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * (2**attempt))
    return random.uniform(0.0, window)


def build_transport(name: str) -> Any:
    from pheasant.sync.worker_transport import HttpTransport

    requested = (name or "http").strip().lower()
    if requested == "grpc":
        from pheasant.sync.grpc_worker import GrpcTransport

        return GrpcTransport()
    if requested != "http":
        logger.warning(
            "Unknown sync.concurrency.worker_transport=%r; using http",
            name,
        )
    return HttpTransport()


class WorkerPool:
    def __init__(
        self,
        endpoints: list[str],
        token: str,
        *,
        timeout: float = 120.0,
        transport: Any | None = None,
        transport_name: str = "http",
        sleep: Any = None,
        clock: Any = time.monotonic,
    ) -> None:
        self._endpoints = [_Endpoint(url=url.rstrip("/")) for url in endpoints if url]
        self._token = token
        self._timeout = float(timeout)
        self._lock = threading.Lock()
        self._sleep = sleep if sleep is not None else cancel_scope.sleep
        self._clock = clock
        self._cursor = 0
        self._transport = transport if transport is not None else build_transport(transport_name)

    def endpoint_health(self) -> dict[str, bool]:
        now = self._clock()
        with self._lock:
            return {
                endpoint.label: not endpoint.breaker.tripped or endpoint.breaker.available(now)
                for endpoint in self._endpoints
            }

    def stats(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "endpoint": endpoint.label,
                    "successes": endpoint.successes,
                    "failures": endpoint.failures,
                    "circuit_open": endpoint.breaker.tripped,
                }
                for endpoint in self._endpoints
            ]

    def publish_health(self) -> None:
        try:
            from pheasant.telemetry import metrics

            for label, up in self.endpoint_health().items():
                metrics.REGISTRY.set("pheasant_worker_up", 1.0 if up else 0.0, endpoint=label)
        except Exception:  # pragma: no cover - telemetry must never fail a sync
            logger.debug("could not publish worker health", exc_info=True)

    def close(self) -> None:
        with self._lock:
            endpoints = list(self._endpoints)
        for endpoint in endpoints:
            while True:
                try:
                    connection = endpoint.idle.popleft()
                except IndexError:
                    break
                self._transport.discard(connection)
        close_transport = getattr(self._transport, "close", None)
        if callable(close_transport):
            close_transport()

    def __enter__(self) -> WorkerPool:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def _order(self) -> list[_Endpoint]:
        now = self._clock()
        with self._lock:
            if not self._endpoints:
                return []
            self._cursor = (self._cursor + 1) % len(self._endpoints)
            rotated = self._endpoints[self._cursor :] + self._endpoints[: self._cursor]
            available = [item for item in rotated if item.breaker.available(now)]
            return available

    @contextmanager
    def _probe(self, endpoint: _Endpoint):
        with self._lock:
            probing = endpoint.breaker.tripped
            if probing:
                endpoint.breaker.probing = True
        try:
            yield
        finally:
            if probing:
                with self._lock:
                    endpoint.breaker.probing = False

    def _record_success(self, endpoint: _Endpoint) -> None:
        with self._lock:
            endpoint.breaker.failures = 0
            endpoint.breaker.probing = False
            endpoint.successes += 1

    def _record_failure(self, endpoint: _Endpoint) -> None:
        with self._lock:
            endpoint.breaker.failures += 1
            endpoint.breaker.probing = False
            endpoint.failures += 1
            if endpoint.breaker.failures == FAILURE_THRESHOLD:
                endpoint.breaker.opened_at = self._clock()
                logger.warning(
                    "Remote preparation worker %s failed %d times in a row; skipping it for %.0fs",
                    endpoint.label,
                    FAILURE_THRESHOLD,
                    BREAKER_RESET_SECONDS,
                )
            elif endpoint.breaker.failures > FAILURE_THRESHOLD:
                endpoint.breaker.opened_at = self._clock()

    def prepare_batch(
        self,
        tasks: list[dict[str, Any]],
        *,
        deadline: float | None = None,
    ) -> list[ParsedArtifact | None]:
        if not tasks:
            return []
        keys = [_idempotency_key(task) for task in tasks]
        return self._with_failover(
            lambda endpoint, remaining: self._dispatch(endpoint, tasks, keys, remaining),
            deadline,
        )

    def extract_pages(
        self,
        content: bytes,
        first: int,
        stop: int,
        *,
        deadline: float | None = None,
        math: bool = False,
    ) -> list[str]:
        extract = getattr(self._transport, "extract_pages", None)
        if extract is None:
            raise TaskRejected("this worker transport cannot extract PDF page ranges")

        def call(endpoint: _Endpoint, remaining: float | None) -> list[str]:
            timeout = (
                self._timeout if remaining is None else max(0.001, min(self._timeout, remaining))
            )
            pages = extract(
                endpoint.url, content, first, stop, token=self._token, timeout=timeout, math=math
            )
            if len(pages) != stop - first:
                raise _Retryable(f"worker returned {len(pages)} pages for {stop - first}")
            return pages

        return self._with_failover(call, deadline)

    def _with_failover(self, call: Any, deadline: float | None) -> Any:
        if not self._endpoints:
            raise AllWorkersFailed({})
        reasons: dict[str, str] = {}
        attempt = 0
        while attempt < MAX_ATTEMPTS:
            candidates = self._order()
            if not candidates:
                for endpoint in self._endpoints:
                    reasons.setdefault(endpoint.label, "circuit open")
                break
            progressed = False
            for endpoint in candidates:
                if attempt >= MAX_ATTEMPTS:
                    break
                remaining = self._remaining(deadline)
                if remaining is not None and remaining <= 0:
                    reasons.setdefault(endpoint.label, "deadline exceeded before dispatch")
                    raise AllWorkersFailed(reasons)
                attempt += 1
                progressed = True
                cancel_scope.check()
                try:
                    with self._probe(endpoint):
                        results = call(endpoint, remaining)
                except TaskRejected:
                    self._record_success(endpoint)
                    raise
                except _Retryable as exc:
                    self._record_failure(endpoint)
                    reasons[endpoint.label] = str(exc)
                    if attempt < MAX_ATTEMPTS:
                        self._sleep(_backoff(attempt, exc.retry_after))
                    continue
                except RemoteWorkerError as exc:
                    self._record_failure(endpoint)
                    reasons[endpoint.label] = str(exc)
                    continue
                except Exception as exc:  # noqa: BLE001 - see below
                    self._record_failure(endpoint)
                    reasons[endpoint.label] = f"{type(exc).__name__}: {exc}"
                    logger.warning(
                        "Remote preparation worker %s raised %s; treating it as a worker failure",
                        endpoint.label,
                        type(exc).__name__,
                        exc_info=True,
                    )
                    continue
                self._record_success(endpoint)
                return results
            if not progressed:
                break
        raise AllWorkersFailed(reasons)

    def _remaining(self, deadline: float | None) -> float | None:
        if deadline is None:
            return None
        return deadline - self._clock()

    def _dispatch(
        self,
        endpoint: _Endpoint,
        tasks: list[dict[str, Any]],
        keys: list[str],
        remaining: float | None,
    ) -> list[ParsedArtifact | None]:
        timeout = self._timeout if remaining is None else max(0.001, min(self._timeout, remaining))
        try:
            connection = endpoint.idle.popleft()
        except IndexError:
            connection = None
        body, reuse = self._transport.post(
            connection,
            endpoint.url,
            tasks,
            keys,
            token=self._token,
            timeout=timeout,
            deadline_seconds=remaining,
        )
        if reuse is not None:
            if len(endpoint.idle) < POOL_SIZE:
                endpoint.idle.append(reuse)
            else:
                self._transport.discard(reuse)
        results = body.get("results")
        if not isinstance(results, list) or len(results) != len(tasks):
            raise _Retryable(
                f"worker returned {len(results) if isinstance(results, list) else '?'} "
                f"results for {len(tasks)} tasks"
            )
        prepared: list[ParsedArtifact | None] = []
        for entry in results:
            if not isinstance(entry, dict):
                raise _Retryable("worker returned a malformed result entry")
            if entry.get("error"):
                raise TaskRejected(str(entry["error"]))
            try:
                prepared.append(parsed_from_wire(entry.get("parsed")))
            except IncompatibleResult as exc:
                raise TaskRejected(str(exc)) from exc
        return prepared


class _Retryable(RemoteWorkerError):
    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _idempotency_key(task: dict[str, Any]) -> str:
    import hashlib

    payload = task.get("payload") or {}
    item = task.get("item") or {}
    source = task.get("source") or {}
    digest = payload.get("sha256") or item.get("sha256") or ""
    if not digest:
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()
    key = f"{source.get('name', '')}:{item.get('relative_path', '')}:{digest}"
    extractor = task.get("extractor")
    if extractor is not None:
        raw = json.dumps(extractor, sort_keys=True, separators=(",", ":")).encode("utf-8")
        key += f":x{hashlib.sha256(raw).hexdigest()[:16]}"
    return key
