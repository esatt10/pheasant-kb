from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import Response
from pydantic import BaseModel

from pheasant.services import kb_scope, wiki, wiki_bundle

OPEN = "-"


class BuildBody(BaseModel):
    limit: float | None = None
    pages: list[str] | None = None


class PageBody(BaseModel):
    sentence: str | None = None
    text: str | None = None
    publish: bool | None = None
    undo: bool = False
    plan: str | None = None
    note: str = ""
    revision: int | None = None


class PagesBody(BaseModel):
    pages: list[str]


class PauseBody(BaseModel):
    paused: bool


def _caller(request: Request) -> tuple[str | None, list[str] | None]:
    asked = request.query_params
    return asked.get("principal"), asked.getlist("principal_groups") or None


def register_wiki_routes(app: FastAPI, services: Any) -> None:
    def inside(kb: str) -> Any:
        return kb_scope.bound(services.knowledge_base(None if kb == OPEN else kb))

    @app.get(
        "/kb/{kb}/wiki",
        description="The wiki of one knowledge base: every page you can read, with its summary, "
        "and what the wiki is doing. q finds a page by its words. A kb of - is the open one.",
    )
    def list_wiki(kb: str, request: Request, q: str = "") -> dict:
        who, groups = _caller(request)
        with inside(kb):
            return wiki.index(services, query=q, principal=who, groups=groups)

    @app.get(
        "/kb/{kb}/wiki/export",
        description="The wiki as an Open Knowledge Format bundle in one ZIP file.",
    )
    def export_wiki(kb: str, request: Request) -> Response:
        who, groups = _caller(request)
        with inside(kb):
            name, files = wiki.bundle(services, who, groups)
        return Response(
            wiki_bundle.packed(files),
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @app.get(
        "/kb/{kb}/wiki/measures",
        description="How the wiki does: sentences backed, how soon a page is current after a "
        "sync, and what it cost.",
    )
    def measure_wiki(kb: str) -> dict:
        from pheasant.services import wiki_measures

        with inside(kb):
            return wiki_measures.measures(services)

    @app.get("/kb/{kb}/wiki/held", description="Pages that wait for a steward, with why.")
    def list_held_pages(kb: str, request: Request) -> dict:
        who, groups = _caller(request)
        with inside(kb):
            return wiki.held(services, who, groups)

    @app.post(
        "/kb/{kb}/wiki/compile",
        description="Write the pages that are missing. Without limit it only says how many and "
        "what they would cost; limit is the most this build may cost, in dollars.",
    )
    def compile_wiki(kb: str, body: BuildBody) -> dict:
        with inside(kb):
            return wiki.build(services, limit=body.limit, subjects=body.pages)

    @app.post("/kb/{kb}/wiki/pause", description="Pause or resume the wiki's work here.")
    def pause_wiki(kb: str, body: PauseBody) -> dict:
        with inside(kb):
            return wiki.pause(services, body.paused)

    @app.post(
        "/kb/{kb}/wiki/remove",
        description="Delete pages. They can be brought back for 14 days with /restore.",
    )
    def remove_wiki_pages(kb: str, body: PagesBody) -> dict:
        from pheasant.services import asking_first

        with inside(kb):
            named = {"do": "wiki.remove", "knowledge_base": services.knowledge_base()}
            asked = asking_first.action(services, {**named, "pages": body.pages}, "api")
            return asked or wiki.remove(services, body.pages)

    @app.post("/kb/{kb}/wiki/restore", description="Bring deleted pages back.")
    def restore_wiki_pages(kb: str, body: PagesBody) -> dict:
        with inside(kb):
            return wiki.restore(services, body.pages)

    @app.get(
        "/kb/{kb}/wiki/{slug}",
        description="One page: its sentences with citations and whether each is supported, its "
        "sources, version and what changed.",
    )
    def read_wiki(kb: str, slug: str, request: Request) -> dict:
        who, groups = _caller(request)
        with inside(kb):
            return wiki.read(services, slug, principal=who, groups=groups)

    @app.patch(
        "/kb/{kb}/wiki/{slug}",
        description="Change a page as its steward: sentence and text (empty text removes it), "
        "publish true or false for a waiting version, undo, or plan pin, unpin, drop, keep or "
        "note. An edited sentence is checked against its sources like any other.",
    )
    def change_wiki(kb: str, slug: str, body: PageBody, request: Request) -> dict:
        who, groups = _caller(request)
        with inside(kb):
            return wiki.steward(
                services,
                slug,
                sentence=body.sentence,
                text=body.text,
                publish=body.publish,
                undo_last=body.undo,
                plan_action=body.plan,
                note=body.note,
                revision=body.revision,
                principal=who,
                groups=groups,
            )
