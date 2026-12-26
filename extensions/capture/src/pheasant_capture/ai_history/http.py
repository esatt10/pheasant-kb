from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.background import BackgroundTask

from pheasant_capture.ai_history import (
    bundle,
    edits,
    forget,
    imports,
    marks,
    patterns,
    settings,
    views,
)
from pheasant_capture.ai_history import context as brief
from pheasant_capture.ai_history.errors import HistoryChanged
from pheasant_capture.ai_history.views import Filters


class Patch(BaseModel):
    action: str
    revision: int
    name: str | None = None
    into: str | None = None
    channel: str | None = None
    conversation: str | None = None
    groups: list[str] | None = None
    conversations: list[str] | None = None
    first: int | None = None
    last: int | None = None


class Settings(BaseModel):
    model_config = ConfigDict(extra="allow")


class Suggestion(BaseModel):
    id: str


class Mark(BaseModel):
    mark: str
    note: str = ""


class ContextBody(BaseModel):
    channel: str | None = None
    repository: str | None = None
    topic: str | None = None
    query: str | None = None
    voices: list[str] | None = None
    since: str | None = None
    until: str | None = None
    brief: bool = True
    max_tokens: int = 6000


KINDS = {"channels": "channel", "conversations": "conversation", "topics": "topic"}


def stale(exc: HistoryChanged) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={
            "detail": str(exc),
            "code": exc.code,
            "retryable": False,
            "current": exc.current,
        },
    )


def register_history_routes(app: FastAPI, *, services: Any) -> None:
    @app.get("/ai-history", description="Each AI product: on or off, newest conversation, gaps.")
    def ai_history_products() -> dict:
        return views.products(services)

    @app.delete("/ai-history", description="Forget by product, channel, topic, conversation, time.")
    def forget_ai_history(
        product: str | None = None,
        channel: str | None = None,
        topic: str | None = None,
        conversation: str | None = None,
        session: str | None = None,
        since: str | None = None,
        until: str | None = None,
        everything: bool = False,
        preview: bool = False,
    ) -> dict:
        given = Filters(
            product=product,
            channel=channel,
            topic=topic,
            conversation=conversation,
            session=session,
            since=since,
            until=until,
        )
        return forget.forget(services, given, everything=everything, preview=preview)

    @app.get("/ai-history/settings", description="Your AI history settings.")
    def ai_history_settings() -> dict:
        return settings.get(services)

    @app.put("/ai-history/settings", description="Switch products on, pause, leave groups out.")
    def put_ai_history_settings(body: Settings) -> dict:
        return settings.put(services, body.model_dump())

    @app.get("/ai-history/changes", description="Every addition, edit and removal, in order.")
    def ai_history_changes(after: int = 0, limit: int = 200) -> dict:
        return views.changes(services, after, limit)

    @app.post("/ai-history/changes/{change_id}/undo", description="Undo one of your edits.")
    def undo_ai_history(change_id: str) -> Any:
        try:
            return edits.undo(services, change_id)
        except HistoryChanged as exc:
            return stale(exc)

    @app.post("/ai-history/suggestions/dismiss", description="Keep two channels apart.")
    def keep_apart(body: Suggestion) -> dict:
        return edits.keep_apart(services, body.id)

    def file(path: Path, name: str, kind: str) -> FileResponse:
        return FileResponse(
            path,
            media_type=kind,
            filename=name,
            headers={"Cache-Control": "no-store"},
            background=BackgroundTask(path.unlink, missing_ok=True),
        )

    @app.get("/ai-history/bundle", description="Everything as one OKF 0.3 folder, zipped.")
    def ai_history_bundle() -> FileResponse:
        return file(bundle.taken_out(services), "ai-history.zip", "application/zip")

    @app.get("/ai-history/parquet", description="Every line as one Parquet file.")
    def ai_history_parquet() -> FileResponse:
        kind = "application/vnd.apache.parquet"
        return file(patterns.parquet(services), "ai-history.parquet", kind)

    @app.get("/ai-history/patterns", description="Exchanges by product, and what repeats.")
    def ai_history_patterns(
        channel: str | None = None,
        topic: str | None = None,
        product: str | None = None,
        since: str | None = None,
        until: str | None = None,
    ) -> dict:
        given = Filters(channel=channel, topic=topic, product=product, since=since, until=until)
        return patterns.read(services, given)

    @app.get("/ai-history/imports", description="Your imports and their state.")
    def ai_history_imports() -> dict:
        return imports.listing(services)

    @app.post("/ai-history/imports", description="Send an export file; get a preview with counts.")
    async def add_import(
        request: Request,
        name: str = "",
        product: str | None = None,
        store: bool = False,
    ) -> dict:
        import anyio.to_thread

        with imports.Upload() as upload:
            async for block in request.stream():
                upload.write(block)
            path = upload.ready()
            return await anyio.to_thread.run_sync(
                lambda: imports.add(services, path, name=name, product=product, keep=store)
            )

    @app.post("/ai-history/imports/{import_id}/store", description="Store a previewed import.")
    def store_import(import_id: str, take_names: bool = False) -> dict:
        return imports.keep_import(services, import_id, take_names=take_names)

    @app.delete("/ai-history/imports/{import_id}", description="Throw a preview away.")
    def discard_import(import_id: str) -> dict:
        return imports.discard(services, import_id)

    @app.post("/ai-history/context", description="A channel's brief or exchanges, for an agent.")
    def ai_history_context(body: ContextBody) -> dict:
        return brief.read(services, brief.Request(**body.model_dump()))

    @app.post("/ai-history/turns/{turn_id}/mark", description="Confirm a line, or mark it wrong.")
    def mark_turn(turn_id: str, body: Mark) -> dict:
        return marks.mark(services, turn_id, body.mark, body.note)

    @app.get("/ai-history/conversations/{conversation_id}", description="One conversation.")
    def ai_history_conversation(
        conversation_id: str, cursor: str | None = None, limit: int = 100
    ) -> dict:
        return views.conversation(services, conversation_id, cursor, limit)

    @app.get("/ai-history/{view}", description="Your timeline, channels, sessions or topics.")
    def ai_history_view(
        view: str,
        channel: str | None = None,
        topic: str | None = None,
        session: str | None = None,
        conversation: str | None = None,
        product: str | None = None,
        voice: str | None = None,
        since: str | None = None,
        until: str | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> dict:
        given = Filters(channel, topic, session, conversation, product, voice, since, until)
        return views.read(services, view, given, cursor, limit)

    @app.patch("/ai-history/{kind}/{item_id}", description="Rename, join, split or move.")
    def edit_ai_history(kind: str, item_id: str, body: Patch) -> Any:
        given = body.model_dump(exclude={"action", "revision"}, exclude_none=True)
        try:
            return edits.change(
                services, KINDS.get(kind, kind), item_id, body.action, body.revision, **given
            )
        except HistoryChanged as exc:
            return stale(exc)
