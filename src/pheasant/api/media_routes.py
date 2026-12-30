from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel

from pheasant.services import (
    media_doors,
    media_links,
    media_settings,
    media_view,
    media_work,
)

PRIVATE = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"}


class PlaceBody(BaseModel):
    document: str
    source_name: str | None = None

    def ask(self) -> media_view.PlaceRequest:
        return media_view.PlaceRequest(document=self.document, source_name=self.source_name)


class SponsorBody(PlaceBody):
    start_ms: int
    end_ms: int
    verdict: str


class NoteBody(PlaceBody):
    at_ms: int
    text: str


class ApproveBody(BaseModel):
    source_name: str | None = None
    most_dollars: float | None = None


class SourceBody(BaseModel):
    needs_speakers: bool | None = None
    sponsors: str | None = None


class LinksBody(BaseModel):
    urls: list[str] | str


class FoundBody(LinksBody):
    dismiss: bool = False


class SearchBody(BaseModel):
    query: str
    most: int = 8


def register_media_routes(app: FastAPI, services: Any) -> None:
    def place(
        document: str,
        source_name: str | None,
        principal: str | None,
        groups: list[str] | None,
    ) -> media_view.PlaceRequest:
        return media_view.PlaceRequest(
            document=document,
            source_name=source_name,
            principal=principal,
            principal_groups=groups,
        )

    @app.get(
        "/media/record",
        description="What was read from one page document, picture or recording: each page or "
        "moment with its text, time range, boxes, preview and sponsor mark. page, or start_ms "
        "and end_ms, reads one part.",
    )
    def media_record(
        document: str,
        source_name: str | None = None,
        page: int | None = None,
        start_ms: int | None = None,
        end_ms: int | None = None,
        offset: int = 0,
        limit: int = media_view.MOST_UNITS,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> dict:
        return media_view.record(
            services,
            place(document, source_name, principal, principal_groups),
            page=page,
            start_ms=start_ms,
            end_ms=end_ms,
            offset=offset,
            limit=limit,
        )

    @app.get(
        "/media/still",
        description="One page, slide or moment as a JPEG picture. name comes from a result's "
        "preview address.",
    )
    def media_still(
        document: str,
        name: str,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> FileResponse:
        found = media_view.still(
            services, place(document, source_name, principal, principal_groups), name
        )
        return FileResponse(
            found["path"],
            media_type=found["mime_type"],
            headers={**PRIVATE, "Cache-Control": "private, max-age=3600"},
        )

    @app.get(
        "/media/play",
        description="A recording, to play. A Range header plays from the middle.",
    )
    def media_play(
        document: str,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> FileResponse:
        return played(
            media_view.play(services, place(document, source_name, principal, principal_groups))
        )

    @app.post(
        "/media/play-links",
        description="An address a player can open without a sign-in header. It ends in hours.",
    )
    def media_play_link(body: PlaceBody) -> dict:
        return media_doors.link(services, body.ask())

    @app.get(
        "/media/play-links/{ticket}",
        description="Play a recording by an address made with POST /media/play-links.",
    )
    def media_play_ticket(ticket: str) -> FileResponse:
        return played(media_doors.open_link(services, ticket))

    @app.get(
        "/media/status",
        description="What waits to be read, how much was read, what it costs, and each file that "
        "is not read yet or can't be read, with why.",
    )
    def media_status(source_name: str | None = None) -> dict:
        return media_work.status(services, source_name=source_name)

    @app.post(
        "/media/approve",
        description="Say yes to reading what waits because it costs more than the limit. "
        "most_dollars refuses it when the cost has grown past that.",
    )
    def media_approve(body: ApproveBody) -> dict:
        return media_work.approve(
            services, source_name=body.source_name, most_dollars=body.most_dollars
        )

    @app.post("/media/retry", description="Try a file that could not be read once more.")
    def media_retry(body: PlaceBody) -> dict:
        return media_work.retry(services, body.ask())

    @app.post(
        "/media/sponsors",
        description="Mark part of a recording as a sponsor segment (verdict ad) or put it back "
        "(not_an_ad). The choice stays through later syncs.",
    )
    def media_sponsor(body: SponsorBody) -> dict:
        return media_work.mark(services, body.ask(), body.start_ms, body.end_ms, body.verdict)

    @app.put(
        "/media/sources/{source_name}",
        description="How one source's recordings are read: needs_speakers, and sponsors auto, "
        "on or off.",
    )
    def media_source(source_name: str, body: SourceBody) -> dict:
        return media_work.choose(services, source_name, body.model_dump(exclude_none=True))

    @app.get("/media/settings", description="How pages, pictures and video are read here.")
    def media_get_settings() -> dict:
        return media_settings.describe(services)

    @app.put(
        "/media/settings",
        description="Change how pages, pictures and video are read here. null uses the default.",
    )
    def media_put_settings(body: dict[str, Any]) -> dict:
        return media_settings.update(services, body, None)

    @app.post(
        "/media/links/check",
        description="What adding a video, sound or podcast link would do: what becomes "
        "searchable, its length and its cost. Nothing is added.",
    )
    def media_check_links(body: LinksBody) -> dict:
        return media_links.check(services, body.urls, allow_private=True)

    @app.post("/media/links", description="Add videos and sound files by their links.")
    def media_add_links(body: LinksBody) -> dict:
        return media_links.add(services, body.urls, allow_private=True)

    @app.post("/media/links/remove", description="Remove videos that were added by link.")
    def media_remove_links(body: LinksBody) -> dict:
        return media_links.remove(services, body.urls)

    @app.post("/media/links/notes", description="Write a note at a time in an online video.")
    def media_note(body: NoteBody) -> dict:
        return media_links.note(services, body.ask(), body.at_ms, body.text)

    @app.delete("/media/links/notes/{note_id}", description="Delete a note on an online video.")
    def media_drop_note(note_id: str, document: str, source_name: str | None = None) -> dict:
        return media_links.drop_note(services, place(document, source_name, None, None), note_id)

    @app.post(
        "/media/links/google",
        description="Ask Google for timed notes on a public YouTube video. An Admin must allow "
        "it for the knowledge base first.",
    )
    def media_google(body: PlaceBody) -> dict:
        return media_links.ask_google(services, body.ask())

    @app.get(
        "/media/found",
        description="Videos found in the articles of web pages here, that nobody answered yet.",
    )
    def media_found(source_name: str | None = None) -> dict:
        return media_links.found(services, source_name=source_name)

    @app.post("/media/found", description="Add videos found in web pages, or dismiss them.")
    def media_take_found(body: FoundBody) -> dict:
        return media_links.take_found(services, body.urls, dismiss=body.dismiss, allow_private=True)

    @app.post(
        "/media/search",
        description="Find public videos with a connected video search. Results are not kept.",
    )
    def media_search(body: SearchBody) -> dict:
        return media_links.search(services, body.query, body.most)


def played(found: dict[str, Any]) -> FileResponse:
    return FileResponse(
        found["path"],
        media_type=found["mime_type"],
        headers={
            **PRIVATE,
            "Cache-Control": "private, no-store",
            "Content-Disposition": "inline",
            "Referrer-Policy": "no-referrer",
        },
    )
