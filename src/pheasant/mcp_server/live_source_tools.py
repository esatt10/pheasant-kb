"""Live sources over MCP: one tool, one action argument.

A mixin plus a registration function, like ``source_url_tools.py``. One
adapter over `services.live_sources`, the operations behind ``/live-sources``.
Searching a live source needs no tool of its own: ``search_context``,
``search_context_batch`` and ``ask_knowledge_base`` take ``live`` and a leading
``@<key>``. This tool is for the rest (add, look, try, keep, switch), and it
is one tool rather than seven because every tool's description is read by
every agent on every connect (``tests/test_mcp_catalog_budget.py``).

The tool is listed under ``knowledge.use``; an action that changes the region
asks for its own permission inside the service (``sources.manage`` to add,
keep or forget, ``settings.manage`` to switch), so a Reader can list and try
live sources and do nothing else.
"""

from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS

ACTIONS = ("list", "describe", "add", "test", "keep", "forget", "settings", "on", "off")


class LiveSourceTools:
    """``services.live_sources`` adapter. Parse, call, return."""

    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def live_sources(  # noqa: PLR0911, PLR0913 - one branch per action, one argument per field
        self,
        knowledge_base: str,
        action: str = "list",
        name: str | None = None,
        endpoint: str | None = None,
        key: str | None = None,
        query: str | None = None,
        item_id: str | None = None,
        options: dict | None = None,
        connection: str | None = None,
        description: str | None = None,
    ) -> dict:
        from pheasant.services import live_sources
        from pheasant.services.errors import InvalidRequest

        self._require_knowledge_base(knowledge_base)
        context, kb = self.services, knowledge_base
        if action not in ACTIONS:
            raise InvalidRequest(f"action is one of {', '.join(ACTIONS)}")
        if action == "list":
            return live_sources.list_all(context, kb)
        if action in {"settings", "on", "off"}:
            changes = dict(options or {})
            if action != "settings":
                changes["enabled"] = action == "on"
            if not changes:
                return live_sources.describe_settings(context, kb)
            return live_sources.update_settings(context, changes, None, kb)
        if not name:
            raise InvalidRequest(f"action {action} needs name")
        if action == "describe":
            return live_sources.describe(context, name, kb)
        if action == "add":
            return live_sources.register(
                context,
                name=name,
                endpoint=str(endpoint or ""),
                kb_id=kb,
                key=key,
                connection=connection,
                description=description,
                live=options,
            )
        if action == "test":
            return live_sources.test(context, name, query, kb)
        if not item_id:
            raise InvalidRequest(f"action {action} needs item_id")
        if action == "keep":
            return live_sources.keep_item(context, name, item_id, kb_id=kb)
        return live_sources.forget_item(context, name, item_id, kb_id=kb)


def register_live_source_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["live_sources"])
    @anticipated
    def live_sources(  # noqa: PLR0913 - one argument per field
        knowledge_base: str,
        action: str = "list",
        name: str | None = None,
        endpoint: str | None = None,
        key: str | None = None,
        query: str | None = None,
        item_id: str | None = None,
        options: dict | None = None,
        connection: str | None = None,
        description: str | None = None,
    ) -> dict:
        """Live sources: systems (an MCP server, a search API) asked at question
        time. action: list | describe | add | test | keep | forget | settings |
        on | off. add: name, endpoint, optional key (the @key) and options
        (mode live|keep_cited|sync_selected, search_tool). test: with query,
        searches once. keep/forget: item_id from a hit. on/off: every live
        source. Search one with a leading @key on search_context or
        ask_knowledge_base; live="exclude" skips them.
        """

        return tools.live_sources(
            knowledge_base,
            action,
            name,
            endpoint,
            key,
            query,
            item_id,
            options,
            connection,
            description,
        )
