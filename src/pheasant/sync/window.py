"""Ordered, byte-aware lookahead shared by the lanes of a writer."""

from __future__ import annotations

import os
import threading
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future
from pathlib import Path
from typing import Any

from pheasant.ingestion.content_types import DOCUMENT_EXTENSIONS
from pheasant.sync.connectors import ConnectorItem
from pheasant.sync.page_batches import settled

BATCH_BYTES = 16 * 1024**2
Batch = list[tuple[int, ConnectorItem]]


def estimate(item: ConnectorItem) -> int:
    # A missing length is common for web sources. Charge a conservative
    # estimate without splitting every small, unknown-length item.
    return max(1, int(item.size_bytes)) if item.size_bytes is not None else 256 * 1024


def batches(items: Iterable[ConnectorItem], count: int) -> Iterator[tuple[int, Batch]]:
    batch: Batch = []
    size = 0
    for position, item in enumerate(items, 1):
        length = estimate(item)
        document = Path(item.relative_path).suffix.lower() in DOCUMENT_EXTENSIONS
        if batch and (document or size + length > BATCH_BYTES):
            yield size, batch
            batch, size = [], 0
        batch.append((position, item))
        size += length
        if document or len(batch) >= count or size >= BATCH_BYTES:
            yield size, batch
            batch, size = [], 0
    if batch:
        yield size, batch


class Budget:
    """Limit estimated input bytes until ordered consumption, including ready results."""

    def __init__(self, limit: int):
        self.limit = limit
        self.used = 0
        self.peak = 0
        self.cond = threading.Condition()

    def take(self, size: int, wait: bool) -> bool:
        with self.cond:
            # A single oversized document can always make progress alone.
            while self.used and self.used + size > self.limit:
                if not wait:
                    return False
                self.cond.wait()
            self.used += size
            self.peak = max(self.peak, self.used)
            return True

    def release(self, size: int) -> None:
        with self.cond:
            self.used -= size
            self.cond.notify_all()


WRITER = Budget(4 * BATCH_BYTES)


def ordered(
    work: Iterable[tuple[int, Any]],
    submit: Callable,
    count: int,
    idle: Callable[[], None] | None,
    budget: Budget = WRITER,
) -> Iterator[Any]:
    pending: deque[tuple[int, Any]] = deque()
    iterator = iter(work)
    upcoming = next(iterator, None)
    try:
        while upcoming is not None or pending:
            # Drain our own queue before waiting for another lane to release.
            while upcoming is not None and len(pending) < count:
                size, value = upcoming
                if not budget.take(size, wait=not pending):
                    break
                try:
                    pending.append((size, submit(value)))
                except BaseException:
                    budget.release(size)
                    raise
                upcoming = next(iterator, None)
            size, entry = pending.popleft()
            try:
                yield settled(entry, idle) if isinstance(entry, Future) else entry
            finally:
                del entry
                budget.release(size)
    finally:
        for size, entry in pending:
            if isinstance(entry, Future) and not entry.cancel():
                entry.add_done_callback(lambda _, amount=size: budget.release(amount))
            else:
                budget.release(size)


def memory_sample(role: str, idle: bool, budget: Budget) -> dict[str, Any]:
    sample = dict(
        pid=os.getpid(),
        role=role,
        idle=idle,
        reserved_bytes=budget.used,
        peak_reserved_bytes=budget.peak,
    )
    try:
        for line in Path("/proc/self/smaps_rollup").read_text().splitlines():
            name, _, value = line.partition(":")
            if name in {"Pss", "Private_Dirty"}:
                sample[name.lower() + "_bytes"] = int(value.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return sample
