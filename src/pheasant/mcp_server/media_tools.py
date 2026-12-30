from __future__ import annotations

from typing import Any

from pheasant.services import kb_scope, media_links, media_settings, media_view, media_work
from pheasant.services.errors import InvalidRequest

CHECKS = (
    "What adding a video, sound or podcast link would do, before adding it: full record (words, "
    "moments and pictures), captions, or a link card; its title, length and cost. Pass several "
    "with one on each line. add_source adds one."
)
FINDS = "Find public videos with a connected video search. Results are for this question only."
DOES = (
    "Look after what is read from pages, pictures, video and sound. action: status (what waits, "
    "what was read, cost, files that can't be read), approve (most_dollars), retry (document), "
    "mark_sponsor or unmark_sponsor (document, start and end in seconds), source (source_name, "
    "needs_speakers, sponsors auto, on or off), settings, change_settings (settings), found "
    "(videos in web pages), add_found or dismiss_found (urls), note (document, start, text), "
    "drop_note (document, note_id), google_notes (document), remove_links (urls)."
)


def lines(said: str) -> list[str]:
    return [one.strip() for one in said.replace(",\n", "\n").splitlines() if one.strip()]


def milliseconds(seconds: float | None, name: str) -> int:
    if seconds is None:
        raise InvalidRequest(f"say the {name} in seconds")
    return int(float(seconds) * 1000)


def register(mcp: Any, tools: Any, anticipated: Any) -> None:
    services = tools.services

    def private() -> bool:
        return bool(services.config.security.allow_agent_private_urls)

    def inside(knowledge_base: str | None) -> Any:
        return kb_scope.bound(services.knowledge_base(knowledge_base))

    @mcp.tool(description=CHECKS)
    @anticipated
    def check_media_link(urls: str, knowledge_base: str | None = None) -> dict:
        with inside(knowledge_base):
            return media_links.check(services, lines(urls), allow_private=private())

    @mcp.tool(description=FINDS)
    @anticipated
    def search_videos(query: str, max_results: int = 8, knowledge_base: str | None = None) -> dict:
        with inside(knowledge_base):
            return media_links.search(services, query, max_results)

    @mcp.tool(description=DOES)
    @anticipated
    def manage_media(  # noqa: PLR0911, PLR0912, PLR0913
        action: str = "status",
        document: str = "",
        source_name: str | None = None,
        urls: str = "",
        start: float | None = None,
        end: float | None = None,
        text: str = "",
        note_id: str = "",
        most_dollars: float | None = None,
        needs_speakers: bool | None = None,
        sponsors: str | None = None,
        settings: dict | None = None,
        knowledge_base: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        place = media_view.PlaceRequest(
            document=document,
            source_name=source_name,
            principal=principal,
            principal_groups=principal_groups,
        )
        with inside(knowledge_base):
            if action == "status":
                return media_work.status(services, source_name=source_name)
            if action == "approve":
                return media_work.approve(
                    services, source_name=source_name, most_dollars=most_dollars, actor=principal
                )
            if action == "retry":
                return media_work.retry(services, place, principal)
            if action in ("mark_sponsor", "unmark_sponsor"):
                return media_work.mark(
                    services,
                    place,
                    milliseconds(start, "start"),
                    milliseconds(end, "end"),
                    "ad" if action == "mark_sponsor" else "not_an_ad",
                    principal,
                )
            if action == "source":
                if not source_name:
                    raise InvalidRequest("name the source")
                changes = {"needs_speakers": needs_speakers, "sponsors": sponsors}
                return media_work.choose(services, source_name, changes, actor=principal)
            if action == "settings":
                return media_settings.describe(services)
            if action == "change_settings":
                return media_settings.update(services, settings or {}, principal)
            if action == "found":
                return media_links.found(services, source_name=source_name)
            if action in ("add_found", "dismiss_found"):
                return media_links.take_found(
                    services,
                    lines(urls),
                    dismiss=action == "dismiss_found",
                    actor=principal,
                    allow_private=private(),
                )
            if action == "note":
                at = milliseconds(start, "start")
                return media_links.note(services, place, at, text, principal)
            if action == "drop_note":
                return media_links.drop_note(services, place, note_id, principal)
            if action == "google_notes":
                return media_links.ask_google(services, place, principal)
            if action == "remove_links":
                return media_links.remove(services, lines(urls), actor=principal)
        raise InvalidRequest(f"unknown action {action!r}; {DOES}")
