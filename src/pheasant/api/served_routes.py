from __future__ import annotations

import re
from typing import Any

from fastapi import FastAPI, Response
from pydantic import BaseModel

from pheasant.services import served_grants, served_links

_READS = re.compile(
    r"^/(?:api/)?(?:health|ready|me|auth|models|workspaces|region/status|extensions"
    r"|documents/content|assistant/status|assistant/chat/answers"
    r"|knowledge-bases)(?:/.*)?$"
)
_ASKS = re.compile(
    r"^/(?:api/)?(?:search(?:/batch)?|assistant/chat(?:/stream)?|knowledge-bases(?:/.*)?"
    r"|auth/.*|me/default-knowledge-base|mcp(?:/.*)?)/?$"
)


def is_link(services: Any, kb_id: str) -> bool:
    return served_links.row(services.state, kb_id) is not None


def open_to(path: str, method: str) -> bool:
    if method in ("GET", "HEAD", "OPTIONS"):
        return bool(_READS.match(path) or _ASKS.match(path))
    return bool(_ASKS.match(path))


class GrantBody(BaseModel):
    sources: list[str] | None = None
    mode: str | None = None
    per_minute: int | None = None
    share: float | None = None
    ends_at: str | None = None
    person: str | None = None
    keep_words: bool | None = None
    preview: bool = False


class PartBody(BaseModel):
    grant: str
    source: str
    agree: bool


class AcceptBody(BaseModel):
    invitation: str
    name: str | None = None
    workspace: str | None = None


class LinkBody(BaseModel):
    in_workspace_search: bool | None = None
    keep_words: bool | None = None


def _request(body: GrantBody) -> served_grants.GrantRequest:
    given = body.model_dump(exclude={"preview", "sources"})
    sources = tuple(body.sources) if body.sources is not None else None
    return served_grants.GrantRequest(sources=sources, **given)


def register_served_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/knowledge-bases/grants/requests",
        description=(
            "Parts you own that someone wants to serve to another company, and the ones you asked "
            "for (`services.served_grants.requests`)."
        ),
    )
    def part_requests() -> dict:
        return served_grants.requests(services)

    @app.post(
        "/knowledge-bases/grants/requests",
        description=(
            "Agree to serve a part you own, or decline. A signed-in person. Declining later "
            "withdraws it within seconds. The operation is `services.served_grants.decide`."
        ),
    )
    def decide_part(body: PartBody) -> dict:
        return served_grants.decide(services, body.grant, body.source, body.agree)

    @app.post(
        "/knowledge-bases/grants/accept",
        description=(
            "Accept an invitation to ask another company's knowledge base. An Admin, signed in. "
            "It answers once they confirm. The operation is `services.served_grants.accept`."
        ),
    )
    def accept_invitation(body: AcceptBody) -> dict:
        return served_grants.accept(services, body.invitation, body.name, body.workspace)

    @app.get(
        "/knowledge-bases/{kb_id}/grants",
        description="Who may question this knowledge base (`services.served_grants.listing`).",
    )
    def list_grants(kb_id: str) -> dict:
        return served_grants.listing(services, kb_id)

    @app.post(
        "/knowledge-bases/{kb_id}/grants",
        description=(
            "Serve this knowledge base: another company through an invitation shown once, or one "
            "colleague as `person`. With `preview`, only say what may be served. The operation "
            "is `services.served_grants.create`."
        ),
    )
    def create_grant(kb_id: str, body: GrantBody, response: Response) -> dict:
        if body.preview:
            return served_grants.preview(services, kb_id)
        response.headers["Cache-Control"] = "no-store"
        return served_grants.create(services, kb_id, _request(body))

    @app.patch(
        "/knowledge-bases/{kb_id}/grants/{grant_id}",
        description=(
            "Change the sources, limits, mode or end date. Widening needs a signed-in person "
            "(`services.served_grants.change`)."
        ),
    )
    def change_grant(kb_id: str, grant_id: str, body: GrantBody) -> dict:
        return served_grants.change(services, kb_id, grant_id, _request(body))

    @app.post(
        "/knowledge-bases/{kb_id}/grants/{grant_id}/confirm",
        description=(
            "Confirm the company that accepted, send a new invitation, or take over a paused "
            "grant. A signed-in person (`services.served_grants.confirm`)."
        ),
    )
    def confirm_grant(kb_id: str, grant_id: str, response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        return served_grants.confirm(services, kb_id, grant_id)

    @app.delete(
        "/knowledge-bases/{kb_id}/grants/{grant_id}",
        description="End a grant at once (`services.served_grants.end`).",
    )
    def end_grant(kb_id: str, grant_id: str) -> dict:
        return served_grants.end(services, kb_id, grant_id)

    @app.patch(
        "/knowledge-bases/{kb_id}/served",
        description=(
            "Settings of a knowledge base served to you: whether a workspace-wide search asks "
            "it, and whether your words may be kept (`services.served_links.change`)."
        ),
    )
    def change_served(kb_id: str, body: LinkBody) -> dict:
        return served_links.change(services, kb_id, **body.model_dump())

    @app.delete(
        "/knowledge-bases/{kb_id}/served",
        description="Stop using a knowledge base served to you (`services.served_links.leave`).",
    )
    def leave_served(kb_id: str) -> dict:
        return served_links.leave(services, kb_id)
