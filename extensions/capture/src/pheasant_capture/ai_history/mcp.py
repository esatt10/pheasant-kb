from __future__ import annotations

from pathlib import Path
from typing import Any

from pheasant.services.errors import InvalidRequest
from pheasant_capture.ai_history import context, edits, settings, views
from pheasant_capture.ai_history.views import Filters
from pheasant_capture.descriptions import TOOLS

VIEW_URI = "ui://pheasant/ai-history.html"
VIEW_MIME = "text/html;profile=mcp-app"
FORGET = "/ai-history/products?forget=1"


def act(services: Any, action: str, change: dict[str, Any]) -> dict[str, Any]:
    if action == "forget":
        return {
            "done": False,
            "open": FORGET,
            "says": "Forgetting is a person's step. Give them this link; nothing was removed.",
        }
    if action in ("pause", "resume"):
        return settings.put(services, {"paused": action == "pause"})
    if action == "undo":
        return edits.undo(services, str(change.get("change") or ""))
    kind = str(change.get("kind") or "")
    given = {k: v for k, v in change.items() if k not in ("kind", "id", "revision")}
    if not kind or not change.get("id"):
        raise InvalidRequest("change needs kind, id and the revision you read")
    return edits.change(services, kind, str(change["id"]), action, change.get("revision"), **given)


def register_history_tools(mcp: Any, services: Any, anticipated: Any) -> None:
    @mcp.resource(
        VIEW_URI,
        name="pheasant-ai-history",
        description="Shows your AI history timeline, private to you.",
        mime_type=VIEW_MIME,
        meta={"ui": {"prefersBorder": True, "csp": {"connectDomains": [], "resourceDomains": []}}},
    )
    def history_view() -> str:
        return (Path(__file__).parent / "history_view.html").read_text(encoding="utf-8")

    @mcp.tool(
        meta={"ui": {"resourceUri": VIEW_URI}, "ui/resourceUri": VIEW_URI},
        description=TOOLS["ai_history"],
    )
    @anticipated
    def ai_history(
        view: str = "timeline",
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
        action: str | None = None,
        change: dict | None = None,
    ) -> dict:
        if action:
            return act(services, action, dict(change or {}))
        if view == "conversation":
            return views.conversation(services, str(conversation or ""), cursor, limit)
        if view == "changes":
            return views.changes(services, cursor or 0, limit)
        given = Filters(channel, topic, session, conversation, product, voice, since, until)
        return views.read(services, view, given, cursor, limit)

    @mcp.tool(description=TOOLS["get_context_channel"])
    @anticipated
    def get_context_channel(
        channel: str | None = None,
        repository: str | None = None,
        topic: str | None = None,
        query: str | None = None,
        voices: list[str] | None = None,
        since: str | None = None,
        until: str | None = None,
        brief: bool = True,
        max_tokens: int = 6000,
    ) -> dict:
        return context.read(
            services,
            context.Request(
                channel, repository, topic, query, voices, since, until, brief, max_tokens
            ),
        )

    @mcp.resource("ai-history://channels", mime_type="application/json")
    def channels_resource() -> dict:
        return views.read(services, "channels", Filters(), None, 200)

    @mcp.resource("ai-history://topics", mime_type="application/json")
    def topics_resource() -> dict:
        return views.read(services, "topics", Filters(), None, 200)

    @mcp.resource("ai-history://channels/{channel}", mime_type="application/json")
    def channel_resource(channel: str) -> dict:
        return context.read(services, context.Request(channel=channel, brief=False))
