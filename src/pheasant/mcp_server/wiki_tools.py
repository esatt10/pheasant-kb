from __future__ import annotations

from typing import Any

from pheasant.services import asking_first, kb_scope, wiki, wiki_measures
from pheasant.services.errors import InvalidRequest

LISTS = "The pages of a knowledge base's wiki, with summaries. query finds one by its words."
READS = "One wiki page: sentences with citations and support, sources, and what changed."
DOES = (
    "Look after the wiki. action: status, measures, held (pages waiting for a steward), publish, "
    "turn_down, edit (sentence, text), undo, pin, unpin, drop, keep, note, estimate, build (limit: "
    "the most it may cost in dollars), pause, resume, remove or restore (page: slugs, separated by "
    "commas), export."
)


def slugs(said: str) -> list[str]:
    return [one.strip() for one in said.split(",") if one.strip()]


def register(mcp: Any, tools: Any, anticipated: Any) -> None:
    services = tools.services

    def inside(knowledge_base: str | None) -> Any:
        return kb_scope.bound(services.knowledge_base(knowledge_base))

    @mcp.tool(description=LISTS)
    @anticipated
    def list_wiki_pages(
        query: str = "",
        knowledge_base: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        with inside(knowledge_base):
            return wiki.index(services, query=query, principal=principal, groups=principal_groups)

    @mcp.tool(description=READS)
    @anticipated
    def read_wiki_page(
        page: str,
        knowledge_base: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        with inside(knowledge_base):
            return wiki.read(services, page, principal=principal, groups=principal_groups)

    @mcp.tool(description=DOES)
    @anticipated
    def manage_wiki(
        action: str = "status",
        page: str = "",
        sentence: str = "",
        text: str = "",
        limit: float | None = None,
        knowledge_base: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        who = {"principal": principal, "groups": principal_groups}
        with inside(knowledge_base):
            if action == "status":
                return wiki.status(services)
            if action == "measures":
                return wiki_measures.measures(services)
            if action == "held":
                return wiki.held(services, **who)
            if action in ("publish", "turn_down"):
                return wiki.decide(services, page, action == "publish")
            if action == "edit":
                return wiki.edit(services, page, sentence, text, **who)
            if action == "undo":
                return wiki.undo(services, page)
            if action in ("pin", "unpin", "drop", "keep", "note"):
                return wiki.plan(services, action, page, text)
            if action == "estimate":
                return wiki.build(services, subjects=[page] if page else None)
            if action == "build":
                return wiki.build(services, limit=limit, subjects=[page] if page else None)
            if action in ("pause", "resume"):
                return wiki.pause(services, action == "pause")
            if action == "remove":
                named = {"do": "wiki.remove", "knowledge_base": services.knowledge_base()}
                asked = asking_first.action(services, {**named, "pages": slugs(page)})
                return asked or wiki.remove(services, slugs(page))
            if action == "restore":
                return wiki.restore(services, slugs(page))
            if action == "export":
                return wiki.export(services, **who)
        raise InvalidRequest(f"unknown action {action!r}; {DOES}")
