from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pheasant.services.voice import RelayTarget
from pheasant.telemetry import metrics

logger = logging.getLogger(__name__)

BROWSER_EVENTS = frozenset(
    {"input_audio_buffer.append", "input_audio_buffer.commit", "input_audio_buffer.clear"}
)
DRAIN_SECONDS = 15.0
CONNECT_TIMEOUT_SECONDS = 10.0
MAX_FRAME_BYTES = 1 << 20

CLOSE_NORMAL = 1000
CLOSE_POLICY = 1008
CLOSE_UNAVAILABLE = 1011
CLOSE_TRY_AGAIN = 1013


@dataclass(frozen=True)
class BrowserSide:
    accept: Callable[[], Awaitable[None]]
    receive: Callable[[], Awaitable[str | bytes | None]]
    send: Callable[[str | bytes], Awaitable[None]]
    close: Callable[[int, str], Awaitable[None]]


class RelayGate:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = 0

    def acquire(self, limit: int) -> bool:
        with self._lock:
            if self._active >= limit:
                return False
            self._active += 1
            return True

    def release(self) -> None:
        with self._lock:
            self._active = max(0, self._active - 1)

    @property
    def active(self) -> int:
        return self._active


RELAY_METRIC = "pheasant_assistant_voice_relay_total"
metrics.REGISTRY.counter(
    RELAY_METRIC,
    "Relayed dictations, by outcome (connected / completed / provider_closed / time_limit / "
    "frame_too_large / provider_unreachable / refused / busy).",
    ("outcome",),
)


def count(outcome: str) -> None:
    metrics.REGISTRY.inc(RELAY_METRIC, outcome=outcome)


def admitted(frame: str | bytes) -> bool:
    if not isinstance(frame, str):
        return False
    try:
        event = json.loads(frame)
    except ValueError:
        return False
    return isinstance(event, dict) and event.get("type") in BROWSER_EVENTS


async def run(
    browser: BrowserSide,
    target: RelayTarget,
    *,
    connect: Callable[..., Any] | None = None,
    drain_seconds: float | None = None,
) -> str:
    if connect is None:
        from websockets.asyncio.client import connect as websockets_connect

        connect = websockets_connect
    try:
        upstream = await asyncio.wait_for(
            connect(
                target.url,
                additional_headers=target.headers,
                open_timeout=CONNECT_TIMEOUT_SECONDS,
                max_size=MAX_FRAME_BYTES,
            ),
            CONNECT_TIMEOUT_SECONDS + 1,
        )
    except Exception as exc:  # noqa: BLE001 - every failure here is "not reachable"
        logger.warning("voice relay: the transcriber refused or did not answer: %s", exc)
        count("provider_unreachable")
        await browser.close(CLOSE_UNAVAILABLE, "the transcription service could not be reached")
        return "provider_unreachable"

    outcome = "completed"
    try:
        await upstream.send(json.dumps(target.session_event))
        await browser.accept()
        count("connected")

        async def to_browser() -> str:
            async for message in upstream:
                await browser.send(message)
            return "provider_closed"

        async def to_provider() -> str:
            dropped = 0
            while True:
                frame = await browser.receive()
                if frame is None:
                    return "completed"
                if len(frame) > MAX_FRAME_BYTES:
                    return "frame_too_large"
                if admitted(frame):
                    await upstream.send(frame)
                else:
                    dropped += 1
                    if dropped == 1:
                        logger.info("voice relay: dropped a browser event that is not audio")

        drain = DRAIN_SECONDS if drain_seconds is None else drain_seconds
        tasks = {asyncio.ensure_future(to_browser()), asyncio.ensure_future(to_provider())}
        done, pending = await asyncio.wait(
            tasks,
            timeout=target.max_seconds + drain,
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if not done:
            outcome = "time_limit"
        else:
            finished = done.pop()
            outcome = "provider_closed" if finished.exception() else finished.result()
    finally:
        try:
            await upstream.close()
        except Exception:  # noqa: BLE001 - closing a socket that already went
            pass
    reason = {
        "time_limit": "the dictation reached its time limit",
        "frame_too_large": "a frame was too large",
        "provider_closed": "the transcription service closed the session",
    }.get(outcome, "")
    code = CLOSE_POLICY if outcome == "frame_too_large" else CLOSE_NORMAL
    try:
        await browser.close(code, reason)
    except Exception:  # noqa: BLE001 - the browser may already be gone
        pass
    count(outcome)
    return outcome
