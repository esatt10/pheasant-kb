from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import pytest
from starlette.responses import JSONResponse, StreamingResponse

from pheasant.api import offload


async def _chunks() -> Any:
    yield b"a"
    yield b"b"


def _permit() -> tuple[offload.Permit, list[int]]:
    released: list[int] = []
    return offload.Permit(lambda: released.append(1)), released


def test_a_streamed_body_holds_its_permit_until_it_ends() -> None:
    async def run() -> None:
        permit, released = _permit()
        response = StreamingResponse(_chunks(), media_type="application/zip")
        permit.follow("GET", response)
        permit.leave()
        assert released == []
        body = response.body_iterator
        assert await anext(body) == b"a" and released == []
        assert [chunk async for chunk in body] == [b"b"]
        assert released == [1]

    asyncio.run(run())


def test_a_reader_who_leaves_gives_the_permit_back_once() -> None:
    async def run() -> None:
        permit, released = _permit()
        response = StreamingResponse(_chunks(), media_type="text/event-stream")
        permit.follow("POST", response)
        permit.leave()
        await anext(response.body_iterator)
        await response.body_iterator.aclose()
        await response.body_iterator.aclose()
        assert released == [1]

    asyncio.run(run())


def test_a_page_that_only_watches_and_a_plain_answer_hold_nothing() -> None:
    for response in (
        StreamingResponse(_chunks(), media_type="text/event-stream"),
        JSONResponse({}),
    ):
        permit, released = _permit()
        permit.follow("GET", response)
        permit.leave()
        assert released == [1]


def test_a_slow_lookup_does_not_stop_other_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> int:
        ticks = 0
        slow = asyncio.ensure_future(offload.lookup(time.sleep, 0.5))
        while not slow.done():
            await asyncio.sleep(0.01)
            ticks += 1
        return ticks

    assert asyncio.run(run()) > 5
    monkeypatch.setattr(offload, "LOOKUP_SECONDS", 0.05)
    held = threading.Event()

    async def stuck() -> None:
        with pytest.raises(offload.LookupTimedOut):
            await offload.lookup(held.wait, 5)

    asyncio.run(stuck())
    held.set()
