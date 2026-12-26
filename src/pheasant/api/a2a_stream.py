from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

from starlette.concurrency import run_in_threadpool

from pheasant.a2a import protocol as p
from pheasant.persistence import a2a_store as store

POLL_SECONDS = 0.4
KEEP_ALIVE_SECONDS = 15.0
BLOCKING_SECONDS = 600.0


def _ends(event: dict[str, Any]) -> bool:
    if "task" in event:
        state = event["task"]["status"]["state"]
    elif "statusUpdate" in event:
        state = event["statusUpdate"]["status"]["state"]
    else:
        return False
    return state in p.TERMINAL or state in p.INTERRUPTED


class _Woken:
    def __init__(self, run: Any) -> None:
        self.run = run
        self.loop = asyncio.get_running_loop()
        self.event = asyncio.Event()

    def __enter__(self) -> _Woken:
        if self.run is not None:
            with self.run.lock:
                self.run.listeners.append(self._wake)
        return self

    def __exit__(self, *_: Any) -> None:
        if self.run is not None:
            with self.run.lock:
                if self._wake in self.run.listeners:
                    self.run.listeners.remove(self._wake)

    def _wake(self) -> None:
        try:
            self.loop.call_soon_threadsafe(self.event.set)
        except RuntimeError:
            return

    async def wait(self, seconds: float) -> None:
        if self.run is None:
            await asyncio.sleep(min(seconds, POLL_SECONDS))
            return
        try:
            await asyncio.wait_for(self.event.wait(), seconds)
        except TimeoutError:
            pass
        self.event.clear()


async def _next(services: Any, run: Any, task_id: str, seq: int) -> list[tuple[int, dict]]:
    if run is not None:
        with run.lock:
            return [item for item in run.events if item[0] > seq]
    return await run_in_threadpool(store.events_after, services.state, task_id, seq)


async def events(
    services: Any, task_id: str, *, run: Any = None, after: int = -1
) -> AsyncIterator[dict[str, Any] | None]:
    seq = after
    quiet = time.monotonic()
    with _Woken(run) as woken:
        while True:
            finished = run is not None and run.done
            for number, event in await _next(services, run, task_id, seq):
                seq = number
                quiet = time.monotonic()
                yield event
                if number > 0 and _ends(event):
                    return
            if finished:
                return
            if time.monotonic() - quiet >= KEEP_ALIVE_SECONDS:
                quiet = time.monotonic()
                yield None
            await woken.wait(KEEP_ALIVE_SECONDS)


async def settled(services: Any, run: Any) -> dict[str, Any]:
    deadline = time.monotonic() + BLOCKING_SECONDS
    with _Woken(run) as woken:
        while time.monotonic() < deadline:
            with run.lock:
                state = run.state
                if run.done or state in p.TERMINAL or state in p.INTERRUPTED:
                    break
            await woken.wait(5.0)
    row = await run_in_threadpool(store.task_row, services.state, run.task["id"])
    return row["task"] if row else run.task


async def frames(
    source: AsyncIterator[dict[str, Any] | None], render: Callable[[dict[str, Any]], Any]
) -> AsyncIterator[str]:
    async for event in source:
        if event is None:
            yield ": keep-alive\n\n"
        else:
            yield f"data: {json.dumps(render(event), ensure_ascii=False)}\n\n"
