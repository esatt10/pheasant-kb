"""Watched questions, over MCP: watch, list, change, unwatch, notices.

A mixin plus a registration function, like ``archive_tools.py``. Seven
adapters over `services.watches`, the operation behind ``/watches*`` and the
chat's ``@watch`` / ``@unwatch``:

* ``watch_question`` — watch a question (kept as a ``question`` artifact and
  shared by everyone who watches the same words) or any saved artifact;
* ``list_watches`` — the caller's watches, unread changes first;
* ``update_watch`` — pause, resume, or mark changes seen;
* ``unwatch`` — stop watching (``all`` for every watch), idempotent;
* ``list_watch_changes`` — the answer's versions with what moved;
* ``list_watch_notices`` / ``mark_watch_notices_read`` — what was removed or
  paused under the caller's watches.
"""

from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class WatchTools:
    """``services.watches`` adapters. Parse, call, return."""

    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def watch_question(  # noqa: PLR0913 - one argument per field
        self,
        knowledge_base: str,
        question: str | None = None,
        artifact_id: str | None = None,
        sources: list[str] | None = None,
        title: str | None = None,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import watches

        return watches.watch(
            self.services,
            watches.WatchRequest(
                question=question,
                artifact_id=artifact_id,
                principal=principal,
                sources=list(sources or []),
                title=title,
                channel="mcp",
            ),
        )

    def list_watches(
        self,
        knowledge_base: str,
        state: str | None = None,
        limit: int = 200,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import watches

        return watches.list_watches(self.services, principal, state=state, limit=limit)

    def update_watch(
        self,
        knowledge_base: str,
        watch_id: str,
        state: str | None = None,
        seen: bool = False,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import watches

        return watches.update_watch(
            self.services, watch_id, principal, watches.WatchUpdate(state=state, seen=seen)
        )

    def unwatch(self, knowledge_base: str, watch_id: str, principal: str | None = None) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import watches

        return watches.unwatch(self.services, watch_id, principal)

    def list_watch_changes(
        self,
        knowledge_base: str,
        watch_id: str,
        limit: int = 20,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import watches

        return watches.list_changes(self.services, watch_id, principal, limit=limit)

    def list_watch_notices(
        self,
        knowledge_base: str,
        unread_only: bool = False,
        limit: int = 50,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import watch_notices

        return watch_notices.list_notices(
            self.services, principal, unread_only=unread_only, limit=limit
        )

    def mark_watch_notices_read(
        self,
        knowledge_base: str,
        ids: list[str] | None = None,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import watch_notices

        return watch_notices.mark_notices_read(self.services, principal, ids)


def register_watch_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    """Register the watch tools. ``mcp`` and ``anticipated`` are handed in so
    this module imports no SDK, for the reason ``register_readiness_tools`` gives."""

    @mcp.tool(description=TOOLS["watch_question"])
    @anticipated
    def watch_question(  # noqa: PLR0913 - one argument per field
        knowledge_base: str,
        question: str | None = None,
        artifact_id: str | None = None,
        sources: list[str] | None = None,
        title: str | None = None,
        principal: str | None = None,
    ) -> dict:
        """Watch a question, so its answer is checked again after each sync.

        Give question to watch a question: it is answered once and kept as a
        "question" artifact, and anyone who watches the same words (case and
        spacing aside) joins that artifact rather than making another. After a
        sync of the sources its answer drew on, its evidence is looked up again;
        only when a document it rests on changed is it asked again, and a new
        answer becomes a new version (list_watch_changes). Or give artifact_id
        to watch any saved artifact: it is not re-checked unless it is a
        question, but you are told (list_watch_notices) before it is deleted,
        archived or retired. sources limits the re-check; empty means the
        sources its answer cited. Returns the watch, with created_question and
        already_watching."""

        return tools.watch_question(
            knowledge_base, question, artifact_id, sources, title, principal
        )

    @mcp.tool(description=TOOLS["list_watches"])
    @anticipated
    def list_watches(
        knowledge_base: str,
        state: str | None = None,
        limit: int = 200,
        principal: str | None = None,
    ) -> dict:
        """The caller's watches, unread changes first: version, unread count,
        state (active or paused, with why), watchers, and when it was last
        checked and changed. state filters on active or paused."""

        return tools.list_watches(knowledge_base, state, limit, principal)

    @mcp.tool(description=TOOLS["update_watch"])
    @anticipated
    def update_watch(
        knowledge_base: str,
        watch_id: str,
        state: str | None = None,
        seen: bool = False,
        principal: str | None = None,
    ) -> dict:
        """Pause (state "paused") or resume (state "active") one of the caller's
        watches, or mark its changes seen (seen true). A watch paused because
        its artifact was archived resumes when the artifact is restored."""

        return tools.update_watch(knowledge_base, watch_id, state, seen, principal)

    @mcp.tool(description=TOOLS["unwatch"])
    @anticipated
    def unwatch(knowledge_base: str, watch_id: str, principal: str | None = None) -> dict:
        """Stop watching. watch_id is the watch's (= the artifact's) id, or "all"
        for every watch of the caller's. Only the caller's watch ends: the
        artifact, its versions and everyone else's watches stay. A second call
        answers status "not watching", never an error."""

        return tools.unwatch(knowledge_base, watch_id, principal)

    @mcp.tool(description=TOOLS["list_watch_changes"])
    @anticipated
    def list_watch_changes(
        knowledge_base: str,
        watch_id: str,
        limit: int = 20,
        principal: str | None = None,
    ) -> dict:
        """A watched question's answer versions, newest first: the answer before
        and after, the documents added, removed and modified that triggered it,
        and whether the caller has seen it."""

        return tools.list_watch_changes(knowledge_base, watch_id, limit, principal)

    @mcp.tool(description=TOOLS["list_watch_notices"])
    @anticipated
    def list_watch_notices(
        knowledge_base: str,
        unread_only: bool = False,
        limit: int = 50,
        principal: str | None = None,
    ) -> dict:
        """What was removed or paused under the caller's watches, newest first:
        the question and its last answer, the reason (deleted, archived,
        superseded, folder removed, access lost, restored ...), who did it,
        and whether it can be restored."""

        return tools.list_watch_notices(knowledge_base, unread_only, limit, principal)

    @mcp.tool(description=TOOLS["mark_watch_notices_read"])
    @anticipated
    def mark_watch_notices_read(
        knowledge_base: str, ids: list[str] | None = None, principal: str | None = None
    ) -> dict:
        """Mark the caller's notices read: ids, or every unread one when omitted."""

        return tools.mark_watch_notices_read(knowledge_base, ids, principal)
