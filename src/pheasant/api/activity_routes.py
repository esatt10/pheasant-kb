from __future__ import annotations

import asyncio
import json
from typing import Annotated, Any

from fastapi import FastAPI, Header, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

from pheasant.services import activity as activity_service

POLL_SECONDS = 0.5
IDLE_POLL_SECONDS = 2.0
PING_SECONDS = 15.0
RETRY_MILLISECONDS = 3000
MAX_STREAM_SECONDS = 300.0


def register_activity_routes(app: FastAPI, *, services: Any, jobs: Any) -> None:
    @app.get(
        "/activity",
        description=(
            "Every action as one item: requested, waiting, claimed, running, stalled, done."
        ),
    )
    def list_activity(
        knowledge_base: str | None = None,
        limit: int = 50,
        active: bool = False,
        request_id: str | None = None,
    ) -> dict:
        return activity_service.list_activity(
            services, jobs, knowledge_base, limit=limit, active_only=active, request_id=request_id
        )

    @app.delete(
        "/activity/extensions",
        description="Dismiss finished extension work from Activity without removing its output.",
    )
    def clear_extension_activity(
        knowledge_base: str | None = None, item_id: str | None = None
    ) -> dict:
        return activity_service.clear_extension_activity(services, knowledge_base, item_id)

    @app.get(
        "/activity/stream",
        description=(
            "``GET /activity`` as server-sent events: a ``snapshot`` on every change.\n"
            "\n"
            "``since`` is ``Last-Event-ID`` for a client that cannot set headers."
        ),
    )
    async def stream_activity(
        request: Request,
        knowledge_base: str | None = None,
        limit: int = 50,
        last_event_id: Annotated[str | None, Header()] = None,
        since: str | None = None,
    ) -> StreamingResponse:
        first = await run_in_threadpool(
            activity_service.list_activity, services, jobs, knowledge_base, limit=limit
        )
        known = (last_event_id or since or "").strip() or None

        async def publish():
            yield f"retry: {RETRY_MILLISECONDS}\n\n"
            last = known
            snapshot: dict[str, Any] | None = first
            since_ping = 0.0
            elapsed = 0.0
            while elapsed < MAX_STREAM_SECONDS:
                if await request.is_disconnected():
                    return
                if snapshot is None:
                    snapshot = await run_in_threadpool(
                        activity_service.list_activity,
                        services,
                        jobs,
                        knowledge_base,
                        limit=limit,
                    )
                if snapshot["version"] != last:
                    last = snapshot["version"]
                    since_ping = 0.0
                    yield (
                        f"id: {last}\nevent: snapshot\n"
                        f"data: {json.dumps(snapshot, default=str)}\n\n"
                    )
                elif since_ping >= PING_SECONDS:
                    since_ping = 0.0
                    yield ": ping\n\n"
                pause = POLL_SECONDS if snapshot["active_count"] else IDLE_POLL_SECONDS
                snapshot = None
                await asyncio.sleep(pause)
                since_ping += pause
                elapsed += pause

        return StreamingResponse(
            publish(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
