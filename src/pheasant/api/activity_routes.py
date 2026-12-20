"""Activity over HTTP: every action's one record, as a list and as a stream.

Adapters over ``services.activity.list_activity``, the operation MCP
``list_activity`` also calls. ``/activity/stream`` is this transport's own:
server-sent events for a reader that keeps a connection open (the UI), with
the same payload ``GET /activity`` answers, so a reader whose proxy buffers
event streams falls back to polling the list and sees exactly the same thing.

Each event is the whole snapshot, sent when it changes, and its ``id`` is the
snapshot's ``version``. A reader reconnecting with ``Last-Event-ID`` (browsers
send it by themselves) is not sent a snapshot it already has; any other
reconnect gets the current one at once. Because every event is complete,
resuming never depends on the server remembering what it sent.
"""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Any

from fastapi import FastAPI, Header, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

from pheasant.services import activity as activity_service

#: How often the stream compares snapshots. Half a second keeps a change on
#: screen within a second of the registry or the queue seeing it.
POLL_SECONDS = 0.5
#: A comment line this often keeps idle proxies from closing the stream.
PING_SECONDS = 15.0
#: What a browser waits before reconnecting a dropped stream.
RETRY_MILLISECONDS = 3000
#: How long one connection lives. The browser reconnects by itself, sending
#: ``Last-Event-ID``, so closing is invisible to the reader and no connection
#: outlives a deploy or a proxy's idle limit by much.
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
        """Every action as one item: requested, waiting, claimed, running, stalled, done."""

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
        """Dismiss finished extension work from Activity without removing its output."""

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
        """``GET /activity`` as server-sent events: a ``snapshot`` on every change.

        ``since`` is ``Last-Event-ID`` for a client that cannot set headers.
        """

        # Validate before the stream opens, so a bad argument is a 400 here
        # rather than a stream that closes without a word.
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
                snapshot = None
                await asyncio.sleep(POLL_SECONDS)
                since_ping += POLL_SECONDS
                elapsed += POLL_SECONDS

        return StreamingResponse(
            publish(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
