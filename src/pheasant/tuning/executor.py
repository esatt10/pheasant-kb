from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

TUNING_LEASE = "__tuning__"

BACKPRESSURE_INTERVAL_SECONDS = 5.0

DEFAULT_MAX_QUEUE_DEPTH = 1


def _owner() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex}"


@dataclass
class BackpressureGate:
    state: Any
    max_queue_depth: int = DEFAULT_MAX_QUEUE_DEPTH
    respect_sync: bool = True
    queue_depth: Any = None
    interval: float = BACKPRESSURE_INTERVAL_SECONDS
    _last_checked: float = field(default=0.0, repr=False)
    _last_answer: tuple[bool, str] = field(default=(True, ""), repr=False)

    def check(self) -> tuple[bool, str]:
        now = time.monotonic()
        if now - self._last_checked < self.interval:
            return self._last_answer
        self._last_checked = now
        self._last_answer = self._probe()
        return self._last_answer

    def _probe(self) -> tuple[bool, str]:
        try:
            depth = self.queue_depth() if self.queue_depth is not None else None
            if depth is not None and depth >= self.max_queue_depth:
                return False, f"the index queue has {depth} task(s) waiting"
        except Exception:  # noqa: BLE001 - an unreachable broker does not stop a batch
            logger.debug("tuning: index queue depth unavailable", exc_info=True)
        if self.respect_sync:
            try:
                rows = self.state.rows(
                    "SELECT source_id FROM source_leases WHERE source_id NOT LIKE '\\_\\_%' "
                    "ESCAPE '\\'",
                    (),
                )
                if rows:
                    held = ", ".join(str(row["source_id"]) for row in rows[:3])
                    return False, f"a sync holds the lease for {held}"
            except Exception:  # noqa: BLE001
                logger.debug("tuning: source leases unavailable", exc_info=True)
        return True, ""


class TuningLease:
    def __init__(self, state: Any, *, owner: str | None = None, stale_after_seconds: float = 90.0):
        self._lease: Any = None
        try:
            from pheasant.sync.locks import SourceLease

            self._lease = SourceLease(
                state,
                TUNING_LEASE,
                owner=owner or _owner(),
                heartbeat_interval_s=max(2.0, stale_after_seconds / 6.0),
                stale_after_s=stale_after_seconds,
            )
        except Exception:  # noqa: BLE001
            logger.debug("tuning: lease unavailable; running unguarded", exc_info=True)

    def __enter__(self) -> bool:
        if self._lease is None:
            return True
        try:
            return bool(self._lease.try_acquire())
        except Exception:  # noqa: BLE001
            logger.warning(
                "tuning: could not claim the %s lease; running unguarded, so concurrent "
                "replicas may each start a batch",
                TUNING_LEASE,
                exc_info=True,
            )
            return True

    def __exit__(self, exc_type: Any, exc: BaseException | None, _tb: Any) -> None:
        if self._lease is None:
            return
        try:
            self._lease.release()
        except Exception:  # noqa: BLE001
            logger.debug("tuning: lease release failed", exc_info=True)


class Cancelled(RuntimeError): ...


class StoodDown(RuntimeError): ...


@dataclass
class TuningExecutor:
    state: Any
    gate: BackpressureGate | None = None
    cancel_check: Callable[[], str] | None = None
    nice_increment: int = 10
    _thread: threading.Thread | None = field(default=None, repr=False)
    _stop: threading.Event = field(default_factory=threading.Event, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def submit(self, name: str, work: Callable[[], Any]) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, args=(name, work), name=f"pheasant-tuning-{name}", daemon=True
            )
            self._thread.start()
            return True

    def _run(self, name: str, work: Callable[[], Any]) -> None:
        self._lower_priority()
        try:
            work()
        except Cancelled as cancelled:
            logger.info("tuning: %s %s", name, cancelled)
        except StoodDown as stood:
            logger.info("tuning: %s stood down (%s); it will resume", name, stood)
        except Exception:  # noqa: BLE001 - a batch must not take the process down
            logger.exception("tuning: %s failed", name)

    def _lower_priority(self) -> None:
        try:
            os.nice(self.nice_increment)
        except Exception:  # noqa: BLE001 - not permitted everywhere, and fine
            logger.debug("tuning: could not lower thread priority", exc_info=True)

    def stop(self) -> None:
        self._stop.set()

    @property
    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def checkpoint(self) -> None:
        if self.cancel_check is not None:
            try:
                requested_by = self.cancel_check()
            except Exception:  # noqa: BLE001 - a failed check must not stop work
                logger.debug("tuning: cancel check failed", exc_info=True)
                requested_by = ""
            if requested_by:
                raise Cancelled(f"cancelled by {requested_by}")
        if self._stop.is_set():
            raise StoodDown("stop was requested")
        if self.gate is not None:
            ok, reason = self.gate.check()
            if not ok:
                raise StoodDown(reason)
