from __future__ import annotations

import asyncio
import contextvars
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

T = TypeVar("T")

LOOKUP_THREADS = 16
LOOKUP_SECONDS = 10.0
WATCH_TYPE = "text/event-stream"
_pool = ThreadPoolExecutor(LOOKUP_THREADS, thread_name_prefix="pheasant-binding")


class LookupTimedOut(RuntimeError): ...


async def lookup(function: Callable[..., T], *args: Any) -> T:
    context = contextvars.copy_context()
    loop = asyncio.get_running_loop()
    waiting = loop.run_in_executor(_pool, lambda: context.run(function, *args))
    try:
        return await asyncio.wait_for(waiting, LOOKUP_SECONDS)
    except TimeoutError as exc:
        raise LookupTimedOut(f"no answer within {LOOKUP_SECONDS:.0f} seconds") from exc


class Permit:
    def __init__(self, release: Callable[[], None]) -> None:
        self._release: Callable[[], None] | None = release
        self._streaming = False

    def _end(self) -> None:
        release, self._release = self._release, None
        if release is not None:
            release()

    def follow(self, method: str, response: Any) -> None:
        kind = str(response.headers.get("content-type") or "")
        body = getattr(response, "body_iterator", None)
        if body is None or (method == "GET" and kind.startswith(WATCH_TYPE)):
            return
        self._streaming = True

        async def sent() -> AsyncIterator[Any]:
            try:
                async for chunk in body:
                    yield chunk
            finally:
                self._end()

        response.body_iterator = sent()

    def leave(self) -> None:
        if not self._streaming:
            self._end()
