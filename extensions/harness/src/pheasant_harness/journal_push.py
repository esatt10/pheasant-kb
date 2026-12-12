"""Telling a waiting reader that a run's journal moved, instead of letting it poll.

Every view of a run followed it by asking again: the run page's stream polled
the journal every half second, and an agent called ``harness_run_status`` in a
loop. Most of those reads found nothing. Every journal write already goes
through one place (``RunStore.append``), so that place announces it:

* **in the process** -- a counter per run under one condition variable, which
  a waiter blocks on (``wait``) or an async stream checks without a thread
  (``wait_async``);
* **across the fleet** -- one core NATS message per append on
  ``pheasant.harness.journal.<kb>``, when the region runs the broker, so a
  reader on one api replica wakes when a runner on another writes. It is the
  shape ``sync/graph_events.py`` set: fan-out, at-most-once, fail-soft.

A notification is a hint to look, never data: the reader re-reads the journal
from the database. A lost one costs ``BACKSTOP_SECONDS``, the poll that stays
behind it. A region with no broker (the standalone default) is one process, so
the in-process half covers it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

#: The longest a waiter sleeps without re-reading, whatever it was told.
BACKSTOP_SECONDS = 2.0

#: How often an async waiter looks at the in-process counter (no I/O).
ASYNC_TICK_SECONDS = 0.05

SUBJECT = "pheasant.harness.journal"

_condition = threading.Condition()
_latest: dict[str, int] = {}
_remotes: dict[str, Any] = {}
_remote_lock = threading.Lock()


def _bump(run_id: str, seq: int) -> None:
    with _condition:
        if seq > _latest.get(run_id, 0):
            _latest[run_id] = seq
        _condition.notify_all()


def latest(run_id: str) -> int:
    """The newest seq this process has heard of for a run (0: none)."""

    with _condition:
        return _latest.get(run_id, 0)


def notify(kb_id: str, run_id: str, seq: int) -> None:
    """Announce an append that has committed. Never raises, never blocks on the network."""

    _bump(run_id, int(seq))
    remote = _remotes.get(str(kb_id))
    if remote is not None:
        remote.announce(run_id, int(seq))


def wait(run_id: str, after_seq: int, timeout: float) -> bool:
    """Block until this process hears of a seq past ``after_seq``, or ``timeout``."""

    deadline = time.monotonic() + max(0.0, timeout)
    with _condition:
        while _latest.get(run_id, 0) <= after_seq:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            _condition.wait(remaining)
        return True


async def wait_async(run_id: str, after_seq: int, timeout: float) -> bool:
    """``wait`` for an event loop: checks the counter, holds no thread and no connection."""

    deadline = time.monotonic() + max(0.0, timeout)
    while latest(run_id) <= after_seq:
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(ASYNC_TICK_SECONDS)
    return True


def forget(run_id: str) -> None:
    """Drop a finished run's counter, so a long-lived process does not keep them all."""

    with _condition:
        _latest.pop(run_id, None)


class _Remote:
    """One NATS connection per knowledge base: publish appends, hear other replicas'."""

    def __init__(self, notifier: Any, kb_id: str) -> None:
        self.notifier = notifier
        self.kb_id = kb_id
        self.subject = _subject(kb_id)

    def start(self) -> bool:
        async def on_message(message: Any) -> None:
            try:
                body = json.loads(message.data.decode("utf-8"))
                _bump(str(body["run_id"]), int(body["seq"]))
            except Exception:  # noqa: BLE001 - a malformed hint is ignored
                logger.debug("ignored a malformed harness journal hint", exc_info=True)

        async def listen(client: Any) -> None:
            await client.subscribe(self.subject, cb=on_message)

        try:
            self.notifier._run(listen(self.notifier._connect()))
        except Exception:  # noqa: BLE001 - the backstop poll covers it
            logger.warning(
                "Harness journal events are unavailable; run views poll instead", exc_info=True
            )
            return False
        return True

    def announce(self, run_id: str, seq: int) -> None:
        client = getattr(self.notifier, "_client", None)
        loop = getattr(self.notifier, "_loop", None)
        if client is None or loop is None or not getattr(client, "is_connected", False):
            return
        body = json.dumps({"kb_id": self.kb_id, "run_id": run_id, "seq": seq}).encode()
        try:
            # Fire and forget: an append has committed, and the writer must not
            # wait on a broker to carry on.
            asyncio.run_coroutine_threadsafe(client.publish(self.subject, body), loop)
        except Exception:  # noqa: BLE001 - at-most-once, by design
            logger.debug("could not announce a harness journal append", exc_info=True)


def _subject(kb_id: str) -> str:
    from pheasant.sync.graph_events import subject_for

    return subject_for(SUBJECT, kb_id)


def attach(config: Any, kb_id: str, *, factory: Callable[[Any], Any] | None = None) -> bool:
    """Join this knowledge base's journal subject, once per process. Never raises.

    Uses the region's broker exactly when graph commit events do
    (``notifier_from_config``: ``sync.queue`` on, backend ``nats``); otherwise
    it is a no-op and the in-process half is the whole mechanism.
    """

    key = str(kb_id)
    with _remote_lock:
        if key in _remotes:
            return True
        try:
            from pheasant.sync.graph_events import notifier_from_config

            notifier = (factory or notifier_from_config)(config)
        except Exception:  # noqa: BLE001 - fail-soft, as the graph's events are
            logger.debug("no harness journal notifier", exc_info=True)
            return False
        if not getattr(notifier, "enabled", False):
            return False
        remote = _Remote(notifier, key)
        if not remote.start():
            return False
        _remotes[key] = remote
        return True


def detach_all() -> None:
    """Close every connection (tests, shutdown)."""

    with _remote_lock:
        remotes = list(_remotes.values())
        _remotes.clear()
    for remote in remotes:
        try:
            remote.notifier.close()
        except Exception:  # noqa: BLE001 - shutdown must not raise
            pass
