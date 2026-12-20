"""Watched questions, over HTTP: watch, list, mark seen, unwatch, notices.

One router per plane, as `api/app.py`'s ceiling comment asks. Every handler
parses a request and calls `services.watches`; the MCP tools
``watch_question`` / ``list_watches`` / ``update_watch`` / ``unwatch`` /
``list_watch_changes`` / ``list_watch_notices`` / ``mark_watch_notices_read``
call the same functions, and so do the chat's ``@watch`` and ``@unwatch``.
``principal`` is read the way the artifact routes read it, so the auth guard's
binding of the verified caller applies unchanged.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from pydantic import BaseModel, Field

from pheasant.api.artifact_routes import channel
from pheasant.services import watch_notices, watches


class WatchBody(BaseModel):
    #: The question to watch; answered and kept as a ``question`` artifact.
    question: str | None = None
    #: Or an artifact that exists already (any kind can be watched for removal).
    artifact_id: str | None = None
    #: Or an answer the stream kept, by the id the UI sent with the question.
    answer_id: str | None = None
    sources: list[str] = Field(default_factory=list)
    title: str | None = None
    conversation_id: str | None = None
    principal: str | None = None


class WatchPatch(BaseModel):
    #: ``active`` or ``paused``.
    state: str | None = None
    #: Mark every version so far as seen.
    seen: bool = False
    principal: str | None = None


class NoticesRead(BaseModel):
    #: Notice ids; none marks every unread notice of the caller's.
    ids: list[str] | None = None
    principal: str | None = None


def register_watch_routes(app: FastAPI, *, services: Any) -> None:
    @app.post(
        "/watches",
        description=(
            "Watch a question (or an artifact). The answer is kept once and shared:\n"
            "a second person watching the same question joins the same artifact."
        ),
    )
    def watch(body: WatchBody, request: Request) -> dict:
        """Watch a question (or an artifact). The answer is kept once and shared:
        a second person watching the same question joins the same artifact."""

        return watches.watch(services, _request(body, channel(request)))

    @app.get(
        "/watches", description="The caller's watches, unread changes first, with unread totals."
    )
    def list_watches(
        state: str | None = None, limit: int = 200, principal: str | None = None
    ) -> dict:
        """The caller's watches, unread changes first, with unread totals."""

        return watches.list_watches(services, principal, state=state, limit=limit)

    @app.get(
        "/watches/notices",
        description="What was removed or paused under the caller's watches, newest first.",
    )
    def list_notices(
        unread_only: bool = False, limit: int = 50, principal: str | None = None
    ) -> dict:
        """What was removed or paused under the caller's watches, newest first."""

        return watch_notices.list_notices(services, principal, unread_only=unread_only, limit=limit)

    @app.post(
        "/watches/notices/read",
        description="Mark notices read (all of the caller's unread ones without ``ids``).",
    )
    def mark_notices_read(body: NoticesRead) -> dict:
        """Mark notices read (all of the caller's unread ones without ``ids``)."""

        return watch_notices.mark_notices_read(services, body.principal, body.ids)

    @app.get("/watches/{watch_id}", description="One watch with its latest answer.")
    def get_watch(watch_id: str, principal: str | None = None) -> dict:
        """One watch with its latest answer."""

        return watches.get_watch(services, watch_id, principal)

    @app.patch(
        "/watches/{watch_id}", description="Pause or resume a watch, or mark its changes seen."
    )
    def update_watch(watch_id: str, body: WatchPatch) -> dict:
        """Pause or resume a watch, or mark its changes seen."""

        return watches.update_watch(
            services,
            watch_id,
            body.principal,
            watches.WatchUpdate(state=body.state, seen=body.seen),
        )

    @app.delete(
        "/watches/{watch_id}",
        description="Stop watching (``all`` for every watch). The question artifact stays.",
    )
    def unwatch(watch_id: str, principal: str | None = None) -> dict:
        """Stop watching (``all`` for every watch). The question artifact stays."""

        return watches.unwatch(services, watch_id, principal)

    @app.get(
        "/watches/{watch_id}/changes",
        description="The answer's versions, newest first: before, after, and what moved.",
    )
    def list_changes(watch_id: str, limit: int = 20, principal: str | None = None) -> dict:
        """The answer's versions, newest first: before, after, and what moved."""

        return watches.list_changes(services, watch_id, principal, limit=limit)

    @app.post(
        "/artifacts/{artifact_id}/watch",
        description=(
            "Watch a saved artifact: told before it is removed, re-checked if a question."
        ),
    )
    def watch_artifact(artifact_id: str, principal: str | None = None) -> dict:
        """Watch a saved artifact: told before it is removed, re-checked if a question."""

        return watches.watch(
            services, watches.WatchRequest(artifact_id=artifact_id, principal=principal)
        )

    @app.delete("/artifacts/{artifact_id}/watch", description="Stop watching a saved artifact.")
    def unwatch_artifact(artifact_id: str, principal: str | None = None) -> dict:
        """Stop watching a saved artifact."""

        return watches.unwatch(services, artifact_id, principal)


def _request(body: WatchBody, surface: str) -> watches.WatchRequest:
    return watches.WatchRequest(
        question=body.question,
        artifact_id=body.artifact_id,
        answer_id=body.answer_id,
        principal=body.principal,
        sources=list(body.sources),
        title=body.title,
        conversation_id=body.conversation_id,
        channel=surface,
    )
