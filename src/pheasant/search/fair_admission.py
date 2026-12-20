from __future__ import annotations

import threading
import time
from collections import deque

from pheasant.persistence import workspace_scope


class FairAdmission:
    def __init__(self, slots: int) -> None:
        self.slots = slots
        self._free = slots
        self._cond = threading.Condition()
        self._queues: dict[str, deque[object]] = {}
        self._order: deque[str] = deque()

    def _head(self) -> object | None:
        if not self._order:
            return None
        return self._queues[self._order[0]][0]

    def _grant(self, key: str) -> None:
        queue = self._queues[key]
        queue.popleft()
        self._order.popleft()
        if queue:
            self._order.append(key)
        else:
            del self._queues[key]
        self._free -= 1

    def _withdraw(self, key: str, ticket: object) -> None:
        queue = self._queues.get(key)
        if queue is None or ticket not in queue:
            return
        queue.remove(ticket)
        if not queue:
            del self._queues[key]
            self._order.remove(key)

    def acquire(self, timeout: float | None = None, workspace: str | None = None) -> bool:
        key = workspace if workspace is not None else workspace_scope.current()
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        with self._cond:
            if self._free > 0 and not self._order:
                self._free -= 1
                return True
            ticket = object()
            if key not in self._queues:
                self._queues[key] = deque()
                self._order.append(key)
            self._queues[key].append(ticket)
            while True:
                if self._free > 0 and self._head() is ticket:
                    self._grant(key)
                    self._cond.notify_all()
                    return True
                if deadline is None:
                    self._cond.wait()
                    continue
                left = deadline - time.monotonic()
                if left <= 0:
                    self._withdraw(key, ticket)
                    self._cond.notify_all()
                    return False
                self._cond.wait(left)

    def release(self) -> None:
        with self._cond:
            if self._free >= self.slots:
                raise ValueError("FairAdmission released too many times")
            self._free += 1
            self._cond.notify_all()

    def waiting(self) -> dict[str, int]:
        with self._cond:
            return {key: len(queue) for key, queue in self._queues.items()}
