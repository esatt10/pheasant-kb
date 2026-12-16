"""Per-source commit lanes inside the one queue-draining indexer.

The indexer is a region's single commit authority, and it used to run one
queued task at a time: a whole source's sync, start to finish, before it
claimed the next. So a one-file edit in one knowledge base waited behind a
full sync of a web collection in another, for as long as that took -- twenty
minutes and more on the hosted region. Nothing was short of compute; the
queue was serial.

A *lane* is one source's tasks, run in order. The scheduler here claims
tasks as they arrive, files each under its source, and runs up to
``sync.concurrency.index_lanes`` lanes at once in the writer interpreter
(`sync/writer.py`), one task per source at a time. The commit authority does
not move: every lane commits through the engine's one mutex, item by item,
which is how ``sync_all`` has always run ``max_parallel_sources`` sources.
What changes is that a small task no longer waits for a large one to *end*;
it waits for the item in front of it to commit.

Three rules decide which waiting lane runs next:

* **Live before bulk.** A *live* task (an edit, an upload, a save, a sync a
  person asked for) is taken before *bulk* work (a full sync, the beat,
  startup, a catalog refresh), and ``live_lanes`` of the lanes are only ever
  given to live work, so bulk work can never hold all of them.
* **Knowledge bases take turns.** Among tasks of one priority the next lane
  goes to the next knowledge base in rotation, so one with ten sources
  cannot crowd out one with a single source.
* **First come, first served within a knowledge base.**

A task waiting for its lane is claimed from the broker and heartbeated, so
another indexer does not take it; a process that dies lets it be redelivered
as before. ``index_lanes: 1`` never reaches this module: the drainer keeps its
one-task loop.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

LIVE = "live"
BULK = "bulk"
PRIORITIES = (LIVE, BULK)

#: How long the dispatcher sleeps when nothing can start; a claim or a
#: finished lane wakes it at once.
IDLE_WAIT_SECONDS = 0.5


def lane_count(config: Any) -> int:
    """The writer's lanes for ``config``: ``index_lanes``, or one."""

    concurrency = getattr(getattr(config, "sync", None), "concurrency", None)
    return max(1, int(getattr(concurrency, "index_lanes", 1) or 1))


def priority_of(task: Any) -> str:
    """``live`` or ``bulk``: a stated priority, else read off the task.

    A control operation (prune, replace, delete, artifact projection) is a
    person's change taking effect, so it is live. A ``full`` or ``repair``
    pass rereads a whole source, so it is bulk. Anything else -- an
    incremental sync somebody published -- is live unless its publisher said
    otherwise (the beat, startup and catalog refreshes say ``bulk``).
    """

    payload = getattr(task, "payload", None) or {}
    stated = payload.get("priority")
    if stated in PRIORITIES:
        return str(stated)
    if payload.get("operation"):
        return LIVE
    if str(getattr(task, "mode", "") or "") in {"full", "repair"}:
        return BULK
    return LIVE


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass
class Waiting:
    """One claimed task and what the scheduler knows about it."""

    task: Any
    source: str
    kb: str
    priority: str
    claimed_at: str
    claimed: float = field(default_factory=time.monotonic)
    hold: ExitStack = field(default_factory=ExitStack)


class LaneScheduler:
    """Claim, file and run index tasks in per-source lanes.

    ``handle(task)`` runs one task to completion (it raises to fail it), on a
    thread of its own; the scheduler acks or nacks it afterwards, exactly as
    :func:`pheasant.sync.queue.drain` does. ``keepalive(task)`` returns a
    context manager that heartbeats a claimed task (``queue._keepalive``).
    ``extra_work()`` is asked about once a second for a durable intent that is
    not on the broker (the artifact outbox): a ``(source, callable)`` to run as
    a live lane, or ``None``.
    """

    def __init__(
        self,
        queue: Any,
        handle: Callable[[Any], Any],
        *,
        owner: str,
        lanes: int,
        live_lanes: int,
        buffer: int,
        visibility_seconds: float,
        kb_of: Callable[[str], str],
        stop: threading.Event,
        keepalive: Callable[[Any], Any],
        extra_work: Callable[[], tuple[str, Callable[[], Any]] | None] | None = None,
        on_claim_failure: Callable[[BaseException, int], float] | None = None,
    ) -> None:
        self.queue = queue
        self.handle = handle
        self.owner = owner
        self.lanes = max(1, int(lanes))
        reserved = min(max(0, int(live_lanes)), self.lanes - 1)
        #: Lanes bulk work may hold at once; the rest wait for live work.
        self.bulk_lanes = max(1, self.lanes - reserved)
        self.buffer = max(1, int(buffer))
        self.visibility = float(visibility_seconds)
        self.kb_of = kb_of
        self.stop = stop
        self.keepalive = keepalive
        self.extra_work = extra_work
        self.on_claim_failure = on_claim_failure
        self.cond = threading.Condition()
        #: Per source, claimed tasks in arrival order.
        self.waiting: dict[str, deque[Waiting]] = {}
        #: Per source, the task running in its lane.
        self.running: dict[str, Waiting] = {}
        #: Knowledge bases in the order they next get a turn.
        self.turns: deque[str] = deque()
        self.threads: list[threading.Thread] = []
        self.completed = 0

    # -- what is waiting -----------------------------------------------------

    def held(self) -> int:
        with self.cond:
            return sum(len(fifo) for fifo in self.waiting.values())

    def snapshot(self) -> dict[str, Any]:
        """Each lane's state, for status surfaces and tests."""

        with self.cond:
            return {
                "lanes": self.lanes,
                "bulk_lanes": self.bulk_lanes,
                "running": {
                    source: {
                        "task": str(w.task.id),
                        "priority": w.priority,
                        "kb": w.kb,
                        "claimed_at": w.claimed_at,
                    }
                    for source, w in self.running.items()
                },
                "waiting": {
                    source: [
                        {"task": str(w.task.id), "priority": w.priority, "kb": w.kb} for w in fifo
                    ]
                    for source, fifo in self.waiting.items()
                    if fifo
                },
            }

    def admit(self, task: Any) -> Waiting:
        """File a claimed task under its source's lane and keep it claimed."""

        source = str(task.source_id)
        item = Waiting(
            task=task,
            source=source,
            kb=self.kb_of(source),
            priority=priority_of(task),
            claimed_at=now_iso(),
        )
        timing = dict((task.payload or {}).get("_timing") or {})
        timing.setdefault("claimed_at", item.claimed_at)
        timing["priority"] = item.priority
        task.payload = {**(task.payload or {}), "_timing": timing}
        item.hold.enter_context(self.keepalive(task))
        with self.cond:
            self.waiting.setdefault(source, deque()).append(item)
            if item.kb not in self.turns:
                self.turns.append(item.kb)
            self.cond.notify_all()
        return item

    # -- choosing ------------------------------------------------------------

    def next(self) -> Waiting | None:
        """The task to start now, removed from its lane's queue. Holds ``cond``."""

        if len(self.running) >= self.lanes:
            return None
        bulk_running = sum(1 for w in self.running.values() if w.priority == BULK)
        heads = [
            fifo[0] for source, fifo in self.waiting.items() if fifo and source not in self.running
        ]
        for priority in PRIORITIES:
            if priority == BULK and bulk_running >= self.bulk_lanes:
                continue
            pool = [w for w in heads if w.priority == priority]
            if not pool:
                continue
            by_kb: dict[str, list[Waiting]] = {}
            for waiting in pool:
                by_kb.setdefault(waiting.kb, []).append(waiting)
            for _ in range(len(self.turns)):
                kb = self.turns[0]
                self.turns.rotate(-1)
                if kb in by_kb:
                    chosen = min(by_kb[kb], key=lambda w: w.claimed)
                    self.waiting[chosen.source].popleft()
                    return chosen
            # A knowledge base not yet in the rotation (cannot happen through
            # `admit`, but never strand a task over it).
            chosen = min(pool, key=lambda w: w.claimed)
            self.waiting[chosen.source].popleft()
            return chosen
        return None

    # -- running -------------------------------------------------------------

    def _run_lane(self, item: Waiting, work: Callable[[], Any] | None = None) -> None:
        failed: BaseException | None = None
        try:
            if work is not None:
                work()
            else:
                timing = dict((item.task.payload or {}).get("_timing") or {})
                timing["started_at"] = now_iso()
                item.task.payload = {**(item.task.payload or {}), "_timing": timing}
                self.handle(item.task)
        except Exception as exc:  # noqa: BLE001 - one bad source must not stop the rest
            failed = exc
            logger.exception("Task %s (%s) failed", item.task.id, item.source)
        finally:
            item.hold.close()
            if work is None:
                try:
                    if failed is None:
                        self.queue.ack(item.task)
                    else:
                        self.queue.nack(item.task, f"{type(failed).__name__}: {failed}")
                except Exception:  # noqa: BLE001 - a lost ack is a redelivery, said
                    logger.warning("Could not settle index task %s", item.task.id, exc_info=True)
            with self.cond:
                if self.running.get(item.source) is item:
                    del self.running[item.source]
                self.completed += 1
                self.cond.notify_all()

    def _start(self, item: Waiting, work: Callable[[], Any] | None = None) -> None:
        self.running[item.source] = item
        thread = threading.Thread(
            target=self._run_lane,
            args=(item, work),
            name=f"pheasant-lane-{item.source}",
            daemon=True,
        )
        self.threads = [t for t in self.threads if t.is_alive()]
        self.threads.append(thread)
        thread.start()

    def _claim_forever(self) -> None:
        failures = 0
        while not self.stop.is_set():
            with self.cond:
                full = sum(len(f) for f in self.waiting.values()) >= self.buffer
                if full:
                    self.cond.wait(IDLE_WAIT_SECONDS)
                    continue
            try:
                task = self.queue.claim(self.owner, visibility_seconds=self.visibility)
            except Exception as exc:  # noqa: BLE001 - a broker outage is waited out
                failures += 1
                delay = self.on_claim_failure(exc, failures) if self.on_claim_failure else 1.0
                self.stop.wait(delay)
                continue
            if failures:
                logger.warning("index queue claims recovered after %d failures", failures)
                failures = 0
            if task is None:
                continue  # the claim itself waited for a message
            self.admit(task)

    def offer_recovery(
        self, task: Any, work: Callable[[], Any], *, concurrent: bool = False
    ) -> bool:
        """Only admit link repair in spare bulk capacity, behind queued edits."""
        with self.cond:
            if (
                self.stop.is_set()
                or (self.running and not concurrent)
                or task.source_id in self.running
                or any(self.waiting.values())
                or len(self.running) >= self.lanes
                or sum(w.priority == BULK for w in self.running.values()) >= self.bulk_lanes
                or any(
                    (w.task.payload or {}).get("operation") == "recover_links"
                    for w in self.running.values()
                )
            ):
                return False
            source = task.source_id
            self._start(Waiting(task, source, self.kb_of(source), BULK, now_iso()), work)
            return True

    def _maybe_extra(self) -> None:
        """Start the durable non-broker intent, when there is one. Holds ``cond``."""

        if self.extra_work is None or len(self.running) >= self.lanes:
            return
        try:
            found = self.extra_work()
        except Exception:  # noqa: BLE001 - the outbox is retried next second
            logger.warning("Could not read pending artifact work", exc_info=True)
            return
        if not found:
            return
        source, work = found
        if source in self.running:
            return

        class _Synthetic:
            id = f"lane-{source}"
            payload: dict = {}

        item = Waiting(
            task=_Synthetic(),
            source=source,
            kb=self.kb_of(source),
            priority=LIVE,
            claimed_at=now_iso(),
        )
        self._start(item, work)

    def run(self) -> None:
        """Claim and run until ``stop`` is set. Lanes running then finish."""

        claimer = threading.Thread(
            target=self._claim_forever, name="pheasant-lane-claimer", daemon=True
        )
        claimer.start()
        last_extra = 0.0
        try:
            while not self.stop.is_set():
                with self.cond:
                    started = False
                    while (item := self.next()) is not None:
                        self._start(item)
                        started = True
                    if time.monotonic() - last_extra >= 1.0:
                        last_extra = time.monotonic()
                        self._maybe_extra()
                    if not started:
                        self.cond.wait(IDLE_WAIT_SECONDS)
        finally:
            claimer.join(timeout=5)
            with self.cond:
                # Tasks never started go back to the broker when their
                # heartbeat stops: redelivered after the visibility timeout,
                # the mechanism that makes an abrupt stop safe.
                for fifo in self.waiting.values():
                    for waiting in fifo:
                        waiting.hold.close()
                self.waiting.clear()

    def join(self, timeout: float | None = None) -> None:
        """Wait for running lanes (tests; a shutdown does not wait out a sync)."""

        deadline = None if timeout is None else time.monotonic() + timeout
        for thread in list(self.threads):
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            thread.join(remaining)


def lanes_enabled(config: Any) -> bool:
    """Whether the indexer runs lanes: the work queue is on and more than one lane."""

    queue = getattr(getattr(config, "sync", None), "queue", None)
    return bool(getattr(queue, "enabled", False)) and lane_count(config) > 1


def publish_sources(
    engine: Any,
    mode: str,
    *,
    names: list[str] | None = None,
    max_depth: int | None = None,
    full_scan: bool = False,
    scheduled: bool = False,
) -> list[Any]:
    """Publish one *bulk* task per source and return at once.

    With lanes, the beat and startup no longer run ``sync_all`` in the writer,
    where it drained the shared queue itself -- under ``sync_lock``, with every
    other task waiting for the whole pass. They publish, and the lanes run
    what they published beside everything else. Each result says ``queued``
    with its task id; the drainer gives each claimed task its own job.
    """

    import hashlib

    from pheasant.sync.engine import SyncResult
    from pheasant.sync.pipeline import beat_sources, default_interval
    from pheasant.sync.queue import IndexTask, queue_from_config

    config = engine.config
    state = engine.state
    queue = queue_from_config(config, state)
    if queue is None:
        return []
    results: list[Any] = []
    try:
        sources = engine.enabled_sources()
        if names is not None:
            wanted = set(names)
            sources = [s for s in sources if s.name in wanted]
        if scheduled:
            sources = beat_sources(
                sources, state, queue=queue, default_interval=default_interval(config, state)
            )
        for source in (s for s in sources if s.sync.pipeline):
            digest = hashlib.sha256(
                f"{config.knowledge_base_id}\0{source.name}\0{mode}".encode()
            ).hexdigest()[:24]
            task = IndexTask(
                id=f"idx-{digest}",
                source_id=source.name,
                mode=str(mode),
                payload={"max_depth": max_depth, "full_scan": bool(full_scan), "priority": BULK},
                max_attempts=max(1, int(config.sync.queue.max_attempts or 1)),
            )
            try:
                queue.publish(task)
            except Exception as exc:  # noqa: BLE001 - one source's failure is reported
                logger.error("Could not queue %s for indexing: %s", source.name, exc)
                results.append(
                    SyncResult(
                        source.name,
                        0,
                        0,
                        0,
                        0,
                        "queue_unavailable",
                        {"error": f"could not queue the index task: {exc}", "task_id": task.id},
                    )
                )
                continue
            results.append(
                SyncResult(
                    source.name, 0, 0, 0, 0, "queued", {"task_id": task.id, "priority": BULK}
                )
            )
    finally:
        queue.close()
    logger.info("Queued %d source(s) as bulk lane work", len(results))
    return results
