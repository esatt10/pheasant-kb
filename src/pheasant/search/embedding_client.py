from __future__ import annotations

import base64
import email.utils
import http.client
import io
import json
import logging
import random
import re
import socket
import ssl
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import numpy as np

from pheasant import foundry
from pheasant.config import model_abilities
from pheasant.connections import secret
from pheasant.telemetry.spans import instrument

logger = logging.getLogger(__name__)


@dataclass
class QueryEmbeddingMetrics:
    cache_hits: int = 0
    fresh_misses: int = 0
    singleflight_waits: int = 0
    provider_requests: int = 0
    provider_retries: int = 0
    elapsed_seconds: float = 0.0
    failed: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _failed_vectors: dict[tuple, BaseException] = field(default_factory=dict, repr=False)

    def add(self, field_name: str, value: int | float) -> None:
        with self._lock:
            setattr(self, field_name, getattr(self, field_name) + value)

    def remember_failure(self, keys: list[tuple], error: BaseException) -> None:
        with self._lock:
            for key in keys:
                self._failed_vectors[key] = error

    def prior_failure(self, key: tuple) -> BaseException | None:
        with self._lock:
            return self._failed_vectors.get(key)

    def as_dict(self) -> dict[str, int | float]:
        with self._lock:
            return {
                "cache_hits": self.cache_hits,
                "fresh_misses": self.fresh_misses,
                "singleflight_waits": self.singleflight_waits,
                "provider_requests": self.provider_requests,
                "provider_retries": self.provider_retries,
                "elapsed_seconds": self.elapsed_seconds,
                "failed": self.failed,
            }


_ACTIVE_QUERY_EMBEDDING_METRICS: ContextVar[QueryEmbeddingMetrics | None] = ContextVar(
    "pheasant_query_embedding_metrics", default=None
)


@contextmanager
def collect_query_embedding_metrics():
    metrics = QueryEmbeddingMetrics()
    token = _ACTIVE_QUERY_EMBEDDING_METRICS.set(metrics)
    try:
        yield metrics
    finally:
        _ACTIVE_QUERY_EMBEDDING_METRICS.reset(token)


def _record_embedding_provider_request() -> None:
    metrics = _ACTIVE_QUERY_EMBEDDING_METRICS.get()
    if metrics is not None:
        metrics.add("provider_requests", 1)


def _record_embedding_provider_retry() -> None:
    metrics = _ACTIVE_QUERY_EMBEDDING_METRICS.get()
    if metrics is not None:
        metrics.add("provider_retries", 1)


_RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})

_TRANSIENT_ERRORS = (
    ssl.SSLError,
    URLError,
    TimeoutError,
    ConnectionError,
    socket.timeout,
    http.client.HTTPException,
)

_MAX_BACKOFF_SECONDS = 30.0

_POOL: dict[tuple, list[tuple[http.client.HTTPConnection, float]]] = {}
_POOL_LOCK = threading.Lock()

IDLE_REUSE_SECONDS = 50.0

POOL_IDLE_MAX = 16


def _checkout(key: tuple) -> http.client.HTTPConnection | None:
    stale: list[http.client.HTTPConnection] = []
    found = None
    now = time.monotonic()
    with _POOL_LOCK:
        idle = _POOL.get(key) or []
        while idle:
            connection, since = idle.pop()
            if now - since <= IDLE_REUSE_SECONDS:
                found = connection
                break
            stale.append(connection)
    for connection in stale:
        connection.close()
    return found


def _checkin(key: tuple, connection: http.client.HTTPConnection) -> None:
    with _POOL_LOCK:
        idle = _POOL.setdefault(key, [])
        if len(idle) < POOL_IDLE_MAX:
            idle.append((connection, time.monotonic()))
            return
    connection.close()


@instrument("http.embeddings", attributes={"server.service": "embeddings"}, require_parent=True)
def _transport(request: Request, timeout: float) -> bytes:
    return send(request, timeout)


def send(request: Request, timeout: float) -> bytes:
    from urllib.request import getproxies, proxy_bypass

    parts = urlsplit(request.full_url)
    host = parts.hostname or ""
    if parts.scheme in getproxies() and not proxy_bypass(host):
        with urlopen(request, timeout=timeout) as response:
            return response.read()
    key = (parts.scheme, host, parts.port)
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    headers = dict(request.header_items())
    for attempt in range(2):
        connection = _checkout(key)
        reused = connection is not None
        if connection is None:
            https = parts.scheme == "https"
            factory = http.client.HTTPSConnection if https else http.client.HTTPConnection
            connection = factory(host, parts.port, timeout=timeout)
        else:
            connection.timeout = timeout
            if connection.sock is not None:
                connection.sock.settimeout(timeout)
        try:
            connection.request(request.get_method(), target, body=request.data, headers=headers)
            response = connection.getresponse()
            body = response.read()
        except (http.client.RemoteDisconnected, ConnectionError):
            connection.close()
            if reused and attempt == 0:
                continue
            raise
        except BaseException:
            connection.close()
            raise
        if response.will_close:
            connection.close()
        else:
            _checkin(key, connection)
        _ANSWERED.headers = response.headers
        if response.status >= 400:
            fp = io.BytesIO(body)
            url, status, reason = request.full_url, response.status, response.reason
            raise HTTPError(url, status, reason, response.headers, fp)
        return body
    raise AssertionError("unreachable")  # pragma: no cover


def _embedding_values(item: dict[str, Any]) -> list[float]:
    value = item["embedding"]
    if isinstance(value, str):
        return np.frombuffer(base64.b64decode(value), dtype="<f4").astype(float).tolist()
    return [float(v) for v in value]


def _retry_after_seconds(header: str | None, fallback: float) -> float:
    if not header:
        return fallback
    try:
        return max(0.0, float(header))
    except (TypeError, ValueError):
        try:
            retry_at = email.utils.parsedate_to_datetime(header)
            return max(0.0, retry_at.timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            return fallback


_RESET_PART_RE = re.compile(r"([0-9]*\.?[0-9]+)\s*(ms|s|m|h)", re.IGNORECASE)


def _reset_after_seconds(header: str | None) -> float | None:
    if not header:
        return None
    multipliers = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
    parts = _RESET_PART_RE.findall(str(header))
    if not parts:
        try:
            return max(0.0, float(header))
        except (TypeError, ValueError):
            return None
    return sum(float(value) * multipliers[unit.lower()] for value, unit in parts)


_ANSWERED = threading.local()
TOKENS_PER_BYTE = 0.3


def _limit_headers() -> dict[str, float]:
    headers = getattr(_ANSWERED, "headers", None)
    found: dict[str, float] = {}
    for kind in ("requests", "tokens"):
        for part in ("limit", "remaining"):
            try:
                found[f"{part}_{kind}"] = float(headers.get(f"x-ratelimit-{part}-{kind}"))
            except (AttributeError, TypeError, ValueError):
                continue
    return found


class _Allowance:
    def __init__(self) -> None:
        self.limit = 0.0
        self.left = 0.0
        self.at = 0.0

    def available(self, now: float) -> float:
        return min(self.limit, self.left + (now - self.at) * self.limit / 60.0)

    def wait(self, amount: float, now: float) -> float:
        if not self.limit:
            return 0.0
        short = min(amount, self.limit) - self.available(now)
        return short * 60.0 / self.limit if short > 0 else 0.0

    def spend(self, amount: float, now: float) -> None:
        if self.limit:
            self.left, self.at = self.available(now) - amount, now

    def observe(self, limit: float | None, left: float | None, now: float) -> None:
        if not limit or left is None:
            return
        held = self.available(now) if self.limit else left
        self.limit, self.left, self.at = limit, min(left, held), now


class _AdaptiveRateGate:
    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._ceiling = 1
        self._limit = 1
        self._active = 0
        self._successes = 0
        self._blocked_until = 0.0
        self._tokens = _Allowance()
        self._requests = _Allowance()
        self.rate_limit_events = 0
        self.throttle_seconds = 0.0

    def configure(self, ceiling: int) -> None:
        with self._condition:
            self._ceiling = max(1, int(ceiling or 1))
            self._limit = self._ceiling
            self._condition.notify_all()

    def observe(self, limits: dict[str, float]) -> None:
        with self._condition:
            now = time.monotonic()
            for kind, allowance in (("tokens", self._tokens), ("requests", self._requests)):
                allowance.observe(limits.get(f"limit_{kind}"), limits.get(f"remaining_{kind}"), now)

    def acquire(self, timeout: float | None = None, tokens: float = 0.0) -> None:
        from pheasant import cancel_scope

        request_deadline = time.monotonic() + timeout if timeout is not None else None
        while True:
            cancel_scope.check()
            with self._condition:
                now = time.monotonic()
                request_remaining = None if request_deadline is None else request_deadline - now
                if request_remaining is not None and request_remaining <= 0:
                    raise TimeoutError("embedding rate gate exceeded the request deadline")
                cooldown = self._blocked_until - now
                if tokens:
                    refill = max(self._tokens.wait(tokens, now), self._requests.wait(1, now))
                    cooldown = max(cooldown, refill)
                if cooldown <= 0 and self._active < self._limit:
                    self._active += 1
                    self._tokens.spend(tokens, now)
                    self._requests.spend(1, now)
                    return
                wait = min(cooldown, 0.5) if cooldown > 0 else 0.1
                if request_remaining is not None:
                    wait = min(wait, request_remaining)
                self._condition.wait(timeout=max(0.001, wait))

    def succeeded(self) -> None:
        with self._condition:
            self._active = max(0, self._active - 1)
            self._successes += 1
            if self._limit < self._ceiling and self._successes >= self._limit * 4:
                self._limit += 1
                self._successes = 0
            self._condition.notify_all()

    def failed(self) -> None:
        with self._condition:
            self._active = max(0, self._active - 1)
            self._condition.notify_all()

    def throttled(self, wait: float) -> float:
        with self._condition:
            self._active = max(0, self._active - 1)
            self._limit = max(1, self._limit // 2)
            self._successes = 0
            self.rate_limit_events += 1
            self.throttle_seconds += max(0.0, wait)
            deadline = time.monotonic() + max(0.0, wait)
            self._blocked_until = max(self._blocked_until, deadline)
            self._condition.notify_all()
            return deadline

    def finish_cooldown(self, deadline: float) -> None:
        with self._condition:
            if self._blocked_until <= deadline:
                self._blocked_until = 0.0
            self._condition.notify_all()

    @property
    def concurrency(self) -> int:
        with self._condition:
            return self._limit


class OpenAISpecEmbedder:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key_env: str = "OPENAI_API_KEY",
        dimensions: int | None = None,
        batch_size: int = 64,
        timeout: int = 30,
        max_retries: int = 4,
        retry_backoff_seconds: float = 1.0,
        rate_limit_max_wait_seconds: float = 300.0,
    ):
        self.base_url = foundry.openai_v1_url(base_url or "https://api.openai.com/v1")
        self._base64 = urlsplit(self.base_url).hostname == "api.openai.com"
        self.model = model
        self.api_key_env = api_key_env
        self.dimensions = int(dimensions) if dimensions else None
        self.abilities = model_abilities.embedding(model)
        self.batch_size = max(1, int(batch_size or 64))
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))
        self.retry_backoff_seconds = max(0.1, float(retry_backoff_seconds))
        self.rate_limit_max_wait_seconds = max(0.0, float(rate_limit_max_wait_seconds))
        self.calls = 0
        self.texts_embedded = 0
        self._counter_lock = threading.Lock()
        self._rate_gate = _AdaptiveRateGate()

    def ping(self, timeout: float = 5.0) -> bool:
        headers = {"Accept": "application/json"}
        key = secret(self.api_key_env) or ""
        headers.update(foundry.credential_headers(self.base_url, key))
        try:
            _transport(Request(f"{self.base_url}/models", headers=headers, method="GET"), timeout)
            return True
        except Exception:  # noqa: BLE001 - a warm-up, never a failure anyone sees
            return False

    def configure_parallelism(self, ceiling: int) -> None:
        self._rate_gate.configure(ceiling)

    def embed(self, texts: list[str]) -> list[list[float]]:
        return self._embed_all(texts, self.abilities.document_label)

    def embed_queries(self, queries: list[str]) -> list[list[float]]:
        return self._embed_all(queries, self.abilities.query_label)

    def _embed_all(self, texts: list[str], label: str | None) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            vectors.extend(self._embed_batch(texts[start : start + self.batch_size], label))
        return vectors

    def _meter(self, payload: Any) -> None:
        from pheasant.telemetry.usage import EMBEDDING, METER

        reported = payload.get("usage") if isinstance(payload, dict) else None
        if isinstance(reported, dict):
            METER.model_call(
                EMBEDDING,
                self.model,
                reported.get("prompt_tokens") or reported.get("total_tokens"),
            )

    def _post_with_retry(self, request: Request) -> dict[str, Any]:
        from pheasant import cancel_scope
        from pheasant.telemetry import spend_hold
        from pheasant.telemetry.spend import GUARD
        from pheasant.telemetry.usage import EMBEDDING

        cancel_scope.check()
        GUARD.check()
        delay = self.retry_backoff_seconds
        transient_attempt = 0
        rate_limit_attempt = 0
        rate_limit_waited = 0.0
        last: Exception | None = None
        from pheasant.request_budget import DeadlineExceeded, remaining_seconds

        def sleep_with_budget(seconds: float) -> None:
            remaining = remaining_seconds()
            if remaining is None:
                cancel_scope.sleep(seconds)
                return
            if remaining <= 0:
                raise DeadlineExceeded("assistant request deadline exceeded")
            if seconds >= remaining:
                time.sleep(remaining)
                raise DeadlineExceeded("assistant request deadline exceeded")
            time.sleep(seconds)

        while True:
            remaining = remaining_seconds()
            if remaining is not None and remaining <= 0:
                raise DeadlineExceeded("assistant request deadline exceeded")
            try:
                self._rate_gate.acquire(
                    timeout=remaining,
                    tokens=0.0
                    if remaining is not None
                    else len(request.data or b"") * TOKENS_PER_BYTE,
                )
            except TimeoutError as exc:
                if remaining_seconds() is not None and (remaining_seconds() or 0) <= 0:
                    raise DeadlineExceeded("assistant request deadline exceeded") from exc
                raise
            try:
                remaining = remaining_seconds()
                if remaining is not None and remaining <= 0:
                    raise DeadlineExceeded("assistant request deadline exceeded")
                timeout = self.timeout if remaining is None else min(self.timeout, remaining)
                _record_embedding_provider_request()
                _ANSWERED.headers = None
                with spend_hold.hold(EMBEDDING, self.model, request_bytes=len(request.data or b"")):
                    payload = json.loads(_transport(request, timeout).decode("utf-8"))
                    self._meter(payload)
                if remaining_seconds() is not None and (remaining_seconds() or 0) <= 0:
                    raise DeadlineExceeded("assistant request deadline exceeded")
            except HTTPError as exc:  # noqa: PERF203 - retry loop
                if remaining_seconds() is not None and (remaining_seconds() or 0) <= 0:
                    self._rate_gate.failed()
                    raise DeadlineExceeded("assistant request deadline exceeded") from exc
                headers = exc.headers
                if exc.code == 429:
                    retry_after = headers.get("Retry-After") if headers else None
                    resets = [
                        value
                        for value in (
                            _reset_after_seconds(
                                headers.get("x-ratelimit-reset-requests") if headers else None
                            ),
                            _reset_after_seconds(
                                headers.get("x-ratelimit-reset-tokens") if headers else None
                            ),
                        )
                        if value is not None
                    ]
                    fallback = random.uniform(delay * 0.75, delay * 1.25)
                    wait = max([_retry_after_seconds(retry_after, fallback), *resets])
                    rate_limit_attempt += 1
                    budget_exhausted = (
                        not self.rate_limit_max_wait_seconds
                        or rate_limit_waited + wait > self.rate_limit_max_wait_seconds
                        or rate_limit_attempt > 100
                    )
                    if not budget_exhausted:
                        _record_embedding_provider_retry()
                    deadline = self._rate_gate.throttled(0.0 if budget_exhausted else wait)
                    if budget_exhausted:
                        raise
                    rate_limit_waited += wait
                    last = exc
                    request_id = headers.get("x-request-id") if headers else None
                    logger.warning(
                        "embedding provider throttled model=%s request_id=%s; shared cooldown "
                        "%.1fs, concurrency=%d [rate-limit %d, %.1fs cumulative]",
                        self.model,
                        request_id or "unknown",
                        wait,
                        self._rate_gate.concurrency,
                        rate_limit_attempt,
                        rate_limit_waited,
                    )
                    sleep_with_budget(wait)
                    self._rate_gate.finish_cooldown(deadline)
                    delay = min(delay * 2, _MAX_BACKOFF_SECONDS)
                    continue
                self._rate_gate.failed()
                if exc.code not in _RETRYABLE_STATUS or transient_attempt >= self.max_retries:
                    raise
                _record_embedding_provider_retry()
                last = exc
                header = exc.headers.get("Retry-After") if exc.headers else None
                wait = _retry_after_seconds(header, delay)
            except _TRANSIENT_ERRORS as exc:
                self._rate_gate.failed()
                if remaining_seconds() is not None and (remaining_seconds() or 0) <= 0:
                    raise DeadlineExceeded("assistant request deadline exceeded") from exc
                if transient_attempt >= self.max_retries:
                    raise
                _record_embedding_provider_retry()
                last = exc
                wait = random.uniform(delay * 0.75, delay * 1.25)
            except BaseException:
                self._rate_gate.failed()
                raise
            else:
                self._rate_gate.succeeded()
                self._rate_gate.observe(_limit_headers())
                return payload
            transient_attempt += 1
            logger.warning(
                "embedding request failed (%s), retrying in %.1fs [%d/%d]",
                type(last).__name__,
                wait,
                transient_attempt,
                self.max_retries,
            )
            sleep_with_budget(wait)
            delay = min(delay * 2, _MAX_BACKOFF_SECONDS)

    def _embed_batch(self, batch: list[str], label: str | None = None) -> list[list[float]]:
        body: dict[str, Any] = {"model": self.model, "input": list(batch)}
        if self.dimensions:
            body[self.abilities.size_field] = self.dimensions
        if label:
            body["input_type"] = label
        if self._base64:
            body["encoding_format"] = "base64"
        headers = {"Content-Type": "application/json", "User-Agent": "pheasant/0.1"}
        api_key = secret(self.api_key_env) or ""
        headers.update(foundry.credential_headers(self.base_url, api_key))
        request = Request(
            f"{self.base_url}/embeddings",
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        payload = self._post_with_retry(request)
        with self._counter_lock:
            self.calls += 1
            self.texts_embedded += len(batch)
        data = sorted(payload.get("data", []), key=lambda item: int(item.get("index", 0)))
        if len(data) != len(batch):
            raise ValueError(
                f"Embedding endpoint returned {len(data)} embeddings for {len(batch)} inputs"
            )
        return [_embedding_values(item) for item in data]
