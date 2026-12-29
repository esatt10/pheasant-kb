from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pheasant.security import workers

logger = logging.getLogger(__name__)

LIVE = "live"
BULK = "bulk"
PRIORITIES = (LIVE, BULK)

IDLE_WAIT_SECONDS = 0.5

SMALL_ITEMS = 200
UNKNOWN_ITEMS = 1_000_000
AGED_SECONDS = 120.0
EXPECTED_SCOPE = "source:{name}:expected_items"
LISTED_ONE_BY_ONE = frozenset({"web_collection", "web", "api", "single_file"})


def lane_count(config: Any) -> int:
    concurrency = getattr(getattr(config, "sync", None), "concurrency", None)
    return max(1, int(getattr(concurrency, "index_lanes", 1) or 1))


def priority_of(task: Any) -> str:
    payload = getattr(task, "payload", None) or {}
    stated = payload.get("priority")
    if stated in PRIORITIES:
        return str(stated)
    if payload.get("operation"):
        return LIVE
    if str(getattr(task, "mode", "") or "") in {"full", "repair"}:
        return BULK
    return LIVE


def first_load_size(state: Any, source: str) -> int:
    row = state.get_source(source)
    if not row or row.get("last_indexed_at"):
        return 0
    expected = state.get_fingerprint(EXPECTED_SCOPE.format(name=source))
    if expected is not None:
        return int(expected)
    if str(row.get("type") or "") in LISTED_ONE_BY_ONE:
        return len(json.loads(row.get("config_json") or "{}").get("urls") or []) or 1
    return UNKNOWN_ITEMS


def expect(state: Any, source: str, items: int) -> None:
    state.set_fingerprint(EXPECTED_SCOPE.format(name=source), str(int(items)), now_iso())


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass
class Waiting:
    task: Any
    source: str
    kb: str
    priority: str
    claimed_at: str
    claimed: float = field(default_factory=time.monotonic)
    hold: ExitStack = field(default_factory=ExitStack)
    workspace: str = ""
    size: int = 0


class LaneScheduler:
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
        workspace_of: Callable[[str], str] | None = None,
        size_of: Callable[[str], int] | None = None,
        room: Callable[[int], int] | None = None,
    ) -> None:
        self.queue = queue
        self.handle = handle
        self.owner = owner
        self.lanes = max(1, int(lanes))
        reserved = min(max(0, int(live_lanes)), self.lanes - 1)
        self.bulk_lanes = max(1, self.lanes - reserved)
        self.buffer = max(1, int(buffer))
        self.visibility = float(visibility_seconds)
        self.kb_of = kb_of
        self.stop = stop
        self.keepalive = keepalive
        self.extra_work = extra_work
        self.on_claim_failure = on_claim_failure
        self.cond = threading.Condition()
        self.waiting: dict[str, deque[Waiting]] = {}
        self.running: dict[str, Waiting] = {}
        self.turns: deque[str] = deque()
        self.workspace_of = workspace_of or (lambda kb: "")
        self.size_of = size_of or (lambda source: 0)
        self.room = room or (lambda lanes: lanes)
        self.workspace_turns: deque[str] = deque()
        self.kb_turns: dict[str, deque[str]] = {}
        self.threads: list[threading.Thread] = []
        self.completed = 0

    def held(self) -> int:
        with self.cond:
            return sum(len(fifo) for fifo in self.waiting.values())

    def snapshot(self) -> dict[str, Any]:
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
        source = str(task.source_id)
        kb = self.kb_of(source)
        priority, size = self._placed(task, source)
        item = Waiting(
            task=task,
            source=source,
            kb=kb,
            priority=priority,
            claimed_at=now_iso(),
            workspace=self._workspace(kb),
            size=size,
        )
        timing = dict((task.payload or {}).get("_timing") or {})
        timing.setdefault("claimed_at", item.claimed_at)
        timing["priority"] = item.priority
        task.payload = {**(task.payload or {}), "_timing": timing}
        item.hold.enter_context(self.keepalive(task))
        with self.cond:
            self.waiting.setdefault(source, deque()).append(item)
            self._take_turn(item)
            self.cond.notify_all()
        return item

    def _placed(self, task: Any, source: str) -> tuple[str, int]:
        priority = priority_of(task)
        payload = task.payload or {}
        if payload.get("operation"):
            return priority, 0
        try:
            size = int(self.size_of(source) or 0)
        except Exception:  # noqa: BLE001 - an unknown size keeps its stated turn
            logger.debug("size of %s unavailable", source, exc_info=True)
            return priority, 0
        if size > SMALL_ITEMS and payload.get("priority") not in PRIORITIES:
            priority = BULK
        return priority, size

    @staticmethod
    def _aged(item: Waiting) -> bool:
        return time.monotonic() - item.claimed >= AGED_SECONDS

    def _order(self, item: Waiting) -> tuple[int, float]:
        return (0 if self._aged(item) else item.size, item.claimed)

    def _workspace(self, kb: str) -> str:
        try:
            return str(self.workspace_of(kb) or "")
        except Exception:
            return ""

    def _take_turn(self, item: Waiting) -> None:
        if item.kb not in self.turns:
            self.turns.append(item.kb)
        if item.workspace not in self.workspace_turns:
            self.workspace_turns.append(item.workspace)
        kbs = self.kb_turns.setdefault(item.workspace, deque())
        if item.kb not in kbs:
            kbs.append(item.kb)

    def _fair(self, pool: list[Waiting]) -> Waiting | None:
        by_workspace: dict[str, dict[str, list[Waiting]]] = {}
        for waiting in pool:
            by_workspace.setdefault(waiting.workspace, {}).setdefault(waiting.kb, []).append(
                waiting
            )
        for _ in range(len(self.workspace_turns)):
            workspace = self.workspace_turns[0]
            self.workspace_turns.rotate(-1)
            by_kb = by_workspace.get(workspace)
            if not by_kb:
                continue
            kbs = self.kb_turns.setdefault(workspace, deque())
            for _ in range(len(kbs)):
                kb = kbs[0]
                kbs.rotate(-1)
                if kb in by_kb:
                    if kb in self.turns:
                        self.turns.remove(kb)
                        self.turns.append(kb)
                    return min(by_kb[kb], key=self._order)
        return None

    def next(self) -> Waiting | None:
        if len(self.running) >= self.room(self.lanes):
            return None
        bulk_running = sum(1 for w in self.running.values() if w.priority == BULK)
        heads = [
            fifo[0] for source, fifo in self.waiting.items() if fifo and source not in self.running
        ]
        bulk = [w for w in heads if w.priority == BULK] if bulk_running < self.bulk_lanes else []
        live = [w for w in heads if w.priority == LIVE]
        for pool in ([w for w in bulk if self._aged(w)], live, bulk):
            if not pool:
                continue
            fair = self._fair(pool)
            if fair is not None:
                self.waiting[fair.source].popleft()
                return fair
            chosen = min(pool, key=self._order)
            self.waiting[chosen.source].popleft()
            return chosen
        return None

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
            target=workers.running_as(workers.SYNCS, self._run_lane),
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
                if task is None:
                    self._rest()
            except Exception as exc:  # noqa: BLE001 - a broker outage is waited out
                failures += 1
                delay = self.on_claim_failure(exc, failures) if self.on_claim_failure else 1.0
                self.stop.wait(delay)
                continue
            if failures:
                logger.warning("index queue claims recovered after %d failures", failures)
                failures = 0
            if task is None:
                continue
            self.admit(task)

    def _rest(self) -> None:
        wait = getattr(self.queue, "wait_for_work", None)
        if wait is not None:
            wait(self.stop)
        else:
            self.stop.wait(IDLE_WAIT_SECONDS)

    def offer_recovery(
        self, task: Any, work: Callable[[], Any], *, concurrent: bool = False
    ) -> bool:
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
            kb = self.kb_of(source)
            self._start(
                Waiting(task, source, kb, BULK, now_iso(), workspace=self._workspace(kb)), work
            )
            return True

    def _maybe_extra(self) -> None:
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
        claimer = threading.Thread(
            target=workers.running_as(workers.SYNCS, self._claim_forever),
            name="pheasant-lane-claimer",
            daemon=True,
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
                for fifo in self.waiting.values():
                    for waiting in fifo:
                        waiting.hold.close()
                self.waiting.clear()

    def join(self, timeout: float | None = None) -> None:
        deadline = None if timeout is None else time.monotonic() + timeout
        for thread in list(self.threads):
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            thread.join(remaining)


def lanes_enabled(config: Any) -> bool:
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
    import hashlib

    from pheasant.sync.engine import SyncResult
    from pheasant.sync.failures import not_paused
    from pheasant.sync.pipeline import beat_sources, default_interval
    from pheasant.sync.queue import IndexTask, queue_from_config

    config = engine.config
    state = engine.state
    queue = queue_from_config(config, state)
    if queue is None:
        return []
    results: list[Any] = []
    try:
        sources = not_paused(engine.enabled_sources(), state)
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
