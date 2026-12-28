from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from typing import Any
from urllib.error import HTTPError

from pheasant.persistence import commit_fence, pack_tables, reconcile_outbox, workspace_scope
from pheasant.search import embedding_selection
from pheasant.security import workers
from pheasant.sync.partitions import partition_of

logger = logging.getLogger(__name__)

IDLE_SECONDS = 1.0
TEND_SECONDS = 5.0
RETRY_SECONDS = 30.0
MAX_RETRY_SECONDS = 600.0
WANTED = 200
SPEND, KEY, RATE, PROVIDER = "spend_limit", "no_key", "rate_limit", "provider_error"
REGION_WIDE = frozenset({SPEND, KEY, RATE})


def later(engine: Any) -> bool:
    return bool(getattr(engine, "embeds_later", False)) and engine.vectors is not None


def owe(engine: Any, source_name: str, passages: int) -> None:
    if passages <= 0:
        return
    kb = engine.config.knowledge_base_id
    reconcile_outbox.owe_meaning(
        engine.state, kb, source_name, partition_of(kb, source_name), passages
    )
    catcher = getattr(engine, "meaning", None)
    if catcher is not None:
        catcher.wake()


def lacking(engine: Any, source_name: str) -> list[str]:
    from pheasant.sync.file_order import rank

    ids = [
        str(row["id"])
        for row in engine.state.rows("SELECT id FROM chunks WHERE source_id=?", (source_name,))
    ]
    held = engine.vectors.stored(ids)
    prefix = len(f"chunk:{source_name}:")
    return sorted(
        (one for one in ids if one not in held),
        key=lambda one: (rank(one[prefix:].split(":sha256=", 1)[0]), one),
    )


@contextmanager
def paused(engine: Any) -> Iterator[None]:
    catcher = getattr(engine, "meaning", None)
    with catcher.turn if catcher is not None else nullcontext():
        yield


def reason_of(exc: BaseException) -> str:
    from pheasant.connections import ConnectionUnavailable
    from pheasant.telemetry.spend import SpendLimitReached

    if isinstance(exc, SpendLimitReached):
        return SPEND
    if isinstance(exc, ConnectionUnavailable):
        return KEY
    if isinstance(exc, HTTPError):
        if exc.code in {401, 403}:
            return KEY
        if exc.code == 429:
            return RATE
    return PROVIDER


@dataclass
class _Plan:
    rev: str = ""
    ids: deque[str] = field(default_factory=deque)
    failures: int = 0
    until: float = 0.0


class Catcher:
    def __init__(self, engine: Any, owner: str | None = None) -> None:
        from pheasant.cancel_scope import StopSignal

        self.engine = engine
        self.owner = owner
        self.turn = threading.RLock()
        self.signal = StopSignal()
        self._wake = threading.Event()
        self._plans: dict[str, _Plan] = {}
        self._turns: deque[str] = deque()
        self._last: dict[str, float] = {}
        self._workspaces: dict[str, str] = {}
        self._until = 0.0
        self._failures = 0
        self._lease: Any = None
        self._thread: threading.Thread | None = None

    def start(self) -> Catcher:
        self._thread = threading.Thread(
            target=workers.running_as(workers.SYNCS, self._run),
            name="pheasant-meaning",
            daemon=True,
        )
        self._thread.start()
        return self

    def wake(self) -> None:
        self._wake.set()

    def stop(self, timeout: float | None = None) -> None:
        self.signal.set("the writer", "restarting")
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self) -> None:
        from pheasant import cancel_scope
        from pheasant.telemetry import usage as metering

        with (
            workspace_scope.pool(),
            workspace_scope.system(),
            metering.channel("indexing"),
            cancel_scope.bound(self.signal),
        ):
            try:
                while not self.signal.is_set():
                    try:
                        busy = self._leased() and self.round()
                    except Exception:  # noqa: BLE001 - owed work is retried, never lost
                        logger.warning("embedding catch-up failed; retrying", exc_info=True)
                        busy = False
                    if not busy:
                        self._wake.wait(IDLE_SECONDS)
                        self._wake.clear()
            finally:
                if self._lease is not None:
                    self._lease.release()

    def _leased(self) -> bool:
        from pheasant.sync.locks import SourceLease

        if self._lease is None:
            name = f"__meaning__:{self.owner or self.engine.config.knowledge_base_id}"
            self._lease = SourceLease(self.engine.state, name)
        return bool(self._lease.held or self._lease.try_acquire())

    def _workspace(self, source: str) -> str:
        kb = source.split("~", 1)[0] if "~" in source else ""
        if kb not in self._workspaces:
            self._workspaces[kb] = str(self.engine._metered_workspace(source) or "")
        return self._workspaces[kb]

    def _fair(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        by_workspace: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            by_workspace.setdefault(self._workspace(row["source_id"]), []).append(row)
        for workspace in by_workspace:
            if workspace not in self._turns:
                self._turns.append(workspace)
        chosen = []
        for workspace in list(self._turns):
            waiting = by_workspace.get(workspace)
            if waiting:
                chosen.append(min(waiting, key=lambda row: self._last.get(row["source_id"], 0.0)))
        self._turns.rotate(-1)
        return chosen

    def round(self) -> bool:
        engine = self.engine
        with engine.space_lock:
            if engine.syncing == 0:
                embedding_selection.follow_engine(engine)
        if engine.vectors is None or time.monotonic() < self._until:
            return False
        kb = engine.config.knowledge_base_id
        rows = reconcile_outbox.meaning_owed(engine.state, kb, owner=self.owner)
        names = {row["source_id"] for row in rows}
        self._plans = {name: plan for name, plan in self._plans.items() if name in names}
        now = time.monotonic()
        apart = pack_tables.own_index_sources(engine.state) if rows else frozenset()
        ready = [
            row
            for row in rows
            if row["source_id"] not in apart
            and self._plans.setdefault(row["source_id"], _Plan()).until <= now
        ]
        for row in self._fair(ready):
            if self.signal.is_set() or time.monotonic() < self._until:
                break
            self._last[row["source_id"]] = time.monotonic()
            with self.turn:
                self._source(kb, row)
        return bool(ready) and time.monotonic() >= self._until

    def _source(self, kb: str, row: dict[str, Any]) -> None:
        engine, name = self.engine, row["source_id"]
        plan = self._plans.setdefault(name, _Plan())
        if not plan.ids:
            plan.rev = row["rev"]
            plan.ids = deque(lacking(engine, name))
            if not plan.ids:
                version = commit_fence.lance_version(engine.vectors)
                if reconcile_outbox.finish_meaning(engine.state, kb, name, plan.rev, version):
                    self._plans.pop(name, None)
                    self._caught_up(name)
                return
            reconcile_outbox.count_meaning(engine.state, kb, name, plan.rev, len(plan.ids))
        vectors = engine.vectors
        size = max(1, int(vectors.queue_size))
        batch = self._first(row, plan, size)
        while plan.ids and len(batch) < size:
            batch.append(plan.ids.popleft())
        clause, params = engine.state.dialect.in_clause("id", batch)
        texts = engine.state.rows(
            f"SELECT id, artifact_id, source_id, text, text_hash FROM chunks WHERE {clause}",
            tuple(params),
        )
        from pheasant.cancel_scope import Stopped

        try:
            if texts:
                vectors.embed_owed([dict(one) for one in texts], self._alive)
        except Stopped:
            return
        except Exception as exc:  # noqa: BLE001 - meaning waits, words stay searchable
            plan.ids.clear()
            self._blocked(kb, name, plan, exc)
            return
        plan.failures = self._failures = 0
        reconcile_outbox.note_meaning(engine.state, kb, name, done=len(batch))

    def _first(self, row: dict[str, Any], plan: _Plan, size: int) -> list[str]:
        wanted = [str(one) for one in row.get("first") or []][:size]
        if not wanted:
            return []
        waiting = set(plan.ids)
        first = [one for one in wanted if one in waiting]
        if first:
            taken = set(first)
            plan.ids = deque(one for one in plan.ids if one not in taken)
        return first

    def _alive(self, ids: list[str]) -> set[str]:
        clause, params = self.engine.state.dialect.in_clause("id", ids)
        return {
            str(row["id"])
            for row in self.engine.state.rows(
                f"SELECT id FROM chunks WHERE {clause}", tuple(params)
            )
        }

    def _blocked(self, kb: str, name: str, plan: _Plan, exc: BaseException) -> None:
        reason = reason_of(exc)
        now = time.monotonic()
        if reason in REGION_WIDE:
            self._failures += 1
            wait = min(MAX_RETRY_SECONDS, RETRY_SECONDS * 2 ** (self._failures - 1))
            self._until = now + wait
        else:
            plan.failures += 1
            wait = min(MAX_RETRY_SECONDS, RETRY_SECONDS * 2 ** (plan.failures - 1))
            plan.until = now + wait
        logger.warning(
            "%s: embeddings paused (%s), trying again in %.0fs: %s", name, reason, wait, exc
        )
        for row in reconcile_outbox.meaning_owed(self.engine.state, kb, owner=self.owner):
            if row["source_id"] == name or reason in REGION_WIDE:
                reconcile_outbox.note_meaning(
                    self.engine.state, kb, row["source_id"], blocked=reason
                )

    def _caught_up(self, name: str) -> None:
        self.engine.vectors.flush()
        logger.info("%s: every passage can be matched by meaning", name)
        try:
            from pheasant.packs.opening import caught_up

            caught_up(self.engine, name)
        except Exception:  # noqa: BLE001 - a label beside finished work
            logger.warning("could not record %s as caught up", name, exc_info=True)


def tend(stop: threading.Event, state: Any, kb_id: str, owner: str | None, start: Any) -> None:
    def watch() -> None:
        while not stop.wait(TEND_SECONDS):
            try:
                if reconcile_outbox.meaning_owed(state, kb_id, owner=owner):
                    start()
            except Exception:  # noqa: BLE001 - asked again in a moment
                logger.warning("could not check for owed embeddings", exc_info=True)

    threading.Thread(
        target=workers.running_as(workers.SYNCS, watch), name="pheasant-meaning-tend", daemon=True
    ).start()
