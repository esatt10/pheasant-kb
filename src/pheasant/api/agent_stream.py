from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import AsyncIterator, Callable
from contextvars import copy_context
from typing import Any

from starlette.responses import StreamingResponse

from pheasant.security.authorization import PermissionDenied
from pheasant.services.errors import ServiceError, transient_refusal

logger = logging.getLogger(__name__)
Tell = Callable[[dict[str, Any]], None]


def _failure(exc: Exception) -> dict[str, Any]:
    known = exc if isinstance(exc, (PermissionDenied, ServiceError)) else transient_refusal(exc)
    if known is not None:
        said = known.as_dict()
        return {"detail": said.pop("error"), **said}
    logger.exception("a streamed reply failed")
    return {"detail": "That did not work. Say it again.", "code": "INTERNAL_ERROR", "status": 500}


def stream(work: Callable[[Tell], dict[str, Any]]) -> StreamingResponse:
    loop = asyncio.get_running_loop()
    events: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    def tell(event: dict[str, Any] | None) -> None:
        try:
            loop.call_soon_threadsafe(events.put_nowait, event)
        except RuntimeError:
            logger.debug("nobody listens to this reply any more")

    def run() -> None:
        try:
            reply = work(lambda step: tell({"type": "step", **step}))
            tell({"type": "reply", "reply": reply})
        except Exception as exc:  # noqa: BLE001 - the stream has already started
            tell({"type": "error", **_failure(exc)})
        finally:
            tell(None)

    threading.Thread(
        target=copy_context().run, args=(run,), name="pheasant-agent-talk", daemon=True
    ).start()

    async def publish() -> AsyncIterator[str]:
        while (event := await events.get()) is not None:
            yield f"data: {json.dumps(event, default=str)}\n\n"

    return StreamingResponse(
        publish(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
