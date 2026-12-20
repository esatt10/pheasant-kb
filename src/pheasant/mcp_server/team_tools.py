"""Team ready, over MCP: source owners, sharing refresh, verification, audit.

A mixin plus a registration function, like ``watch_tools.py``. Adapters over
the operations behind ``/sources/{name}/owner``,
``/sources/{name}/permissions/refresh``, ``/watches/{id}/verify``,
``/verifications`` and ``/audit``:

* ``set_source_owner`` — hand a source to someone, or clear its owner;
* ``refresh_source_permissions`` — re-read who may open each file of a
  Drive or SharePoint source, as a job (only sharing is rewritten);
* ``verify_answer`` — vouch for a watched question's answer, or withdraw it;
* ``list_verifications`` — verified answers, the ones needing a re-check first;
* ``list_audit_events`` — who did what (Admins), as a page or one file;
* ``stewardship`` — who added a document, who keeps it, its owner where it came
  from, and the suggested stewards a source's owner confirms or dismisses.

A team space's members are ``manage_knowledge_base``'s ``members`` /
``add_member`` / ``remove_member`` actions, beside its visibility.
"""

from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class TeamTools:
    """``services.team`` / ``verification`` / ``audit`` adapters."""

    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def start_sync_source(self, knowledge_base: str, source_name: str) -> dict:  # pragma: no cover
        raise NotImplementedError

    def set_source_owner(
        self, knowledge_base: str, source_name: str, owner: str | None = None
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import team

        return team.set_owner(self.services, source_name, owner, knowledge_base)

    def refresh_source_permissions(self, knowledge_base: str, source_name: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import team

        answer = team.permission_refresh(self.services, source_name, knowledge_base)
        return {**answer, "job": self.start_sync_source(knowledge_base, answer["source"])}

    def verify_answer(
        self,
        knowledge_base: str,
        watch_id: str,
        days: int | None = 90,
        remove: bool = False,
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import verification

        if remove:
            return verification.unverify(self.services, watch_id, principal)
        return verification.verify(self.services, watch_id, days, principal)

    def list_verifications(
        self, knowledge_base: str, state: str | None = None, limit: int = 100
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import verification

        return verification.list_verifications(self.services, state=state, limit=limit)

    def list_audit_events(  # noqa: PLR0913 - one argument per filter
        self,
        knowledge_base: str,
        actor: str | None = None,
        action: str | None = None,
        action_prefix: str | None = None,
        entity_type: str | None = None,
        entity_id: str | None = None,
        via: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 100,
        before: str | None = None,
        format: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import audit

        filters = {
            key: value
            for key, value in {
                "actor": actor,
                "action": action,
                "action_prefix": action_prefix,
                "entity_type": entity_type,
                "entity_id": entity_id,
                "via": via,
                "since": since,
                "until": until,
            }.items()
            if value
        }
        if format:
            return audit.export_events(self.services.state, format=format, **filters)
        return audit.list_events(self.services.state, limit=limit, before=before, **filters)

    def stewardship(  # noqa: PLR0913 - one argument per action's input
        self,
        knowledge_base: str,
        action: str = "suggestions",
        source_name: str | None = None,
        path: str | None = None,
        suggestion_id: str | None = None,
        status: str | None = "suggested",
        principal: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import stewardship
        from pheasant.services.errors import InvalidRequest

        if action == "document":
            return stewardship.document(
                self.services, source_name or "", path or "", knowledge_base, principal
            )
        if action == "source":
            return stewardship.describe_source(self.services, source_name or "", knowledge_base)
        if action == "suggestions":
            return stewardship.list_suggestions(self.services, status, source_name, knowledge_base)
        if action in {"confirm", "dismiss"}:
            return stewardship.decide(self.services, suggestion_id or "", action, knowledge_base)
        raise InvalidRequest("action is document, source, suggestions, confirm or dismiss")


def register_team_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    """Register the Team ready tools; ``mcp`` and ``anticipated`` are handed in
    so this module imports no SDK."""

    @mcp.tool(description=TOOLS["set_source_owner"])
    @anticipated
    def set_source_owner(knowledge_base: str, source_name: str, owner: str | None = None) -> dict:
        """Hand a source to someone by sign-in name or email (owner null clears
        it). The person who adds a source owns it; the current owner or an Admin
        may hand it on. describe_source shows the owner."""

        return tools.set_source_owner(knowledge_base, source_name, owner)

    @mcp.tool(description=TOOLS["refresh_source_permissions"])
    @anticipated
    def refresh_source_permissions(knowledge_base: str, source_name: str) -> dict:
        """Re-read who may open each file of a Google Drive or SharePoint source,
        as a job (follow it with get_job or wait_for_sync). Unchanged files are
        not read again; only their sharing is rewritten. Any other source type
        is refused, since it carries no sharing."""

        return tools.refresh_source_permissions(knowledge_base, source_name)

    @mcp.tool(description=TOOLS["verify_answer"])
    @anticipated
    def verify_answer(
        knowledge_base: str,
        watch_id: str,
        days: int | None = 90,
        remove: bool = False,
        principal: str | None = None,
    ) -> dict:
        """Vouch for a watched question's current answer for days (30, 90 or
        180, or null: until its evidence changes). When a document it rests on
        changes it becomes "needs re-check" and the verifier is told; past its
        days it reads "expired". remove true withdraws it. A verification never
        decides who may read the answer. ask_knowledge_base returns it as
        verification when the same question is asked."""

        return tools.verify_answer(knowledge_base, watch_id, days, remove, principal)

    @mcp.tool(description=TOOLS["list_verifications"])
    @anticipated
    def list_verifications(knowledge_base: str, state: str | None = None, limit: int = 100) -> dict:
        """Verified answers, the ones needing a re-check first: the question, who
        verified it, until when, and its state (verified, needs_recheck, expired).
        state filters on one of those."""

        return tools.list_verifications(knowledge_base, state, limit)

    @mcp.tool(description=TOOLS["list_audit_events"])
    @anticipated
    def list_audit_events(  # noqa: PLR0913 - one argument per filter
        knowledge_base: str,
        actor: str | None = None,
        action: str | None = None,
        action_prefix: str | None = None,
        entity_type: str | None = None,
        entity_id: str | None = None,
        via: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 100,
        before: str | None = None,
        format: str | None = None,
    ) -> dict:
        """Who did what in the region, newest first (Admins): source changes,
        access grants, team members, verifications, controls and prices, each
        with actor, sign-in method and surface (via: ui, api, mcp ...).
        action_prefix selects a family ("source.", "gtm."). since/until are ISO
        times. before is the previous page's next. format "csv" or "jsonl"
        returns every match as one file in content instead of a page."""

        return tools.list_audit_events(
            knowledge_base,
            actor,
            action,
            action_prefix,
            entity_type,
            entity_id,
            via,
            since,
            until,
            limit,
            before,
            format,
        )

    @mcp.tool(description=TOOLS["stewardship"])
    @anticipated
    def stewardship(  # noqa: PLR0913 - one argument per action's input
        knowledge_base: str,
        action: str = "suggestions",
        source_name: str | None = None,
        path: str | None = None,
        suggestion_id: str | None = None,
        status: str | None = "suggested",
        principal: str | None = None,
    ) -> dict:
        """Who added, keeps and answers for documents. action "document"
        (source_name, path): who added it and how, who last synced it, its owner
        and link where it came from (Drive, SharePoint, a web page), and its
        contributions. "source": the same for a whole source, with its stewards.
        "suggestions": stewards suggested from origin owners (status suggested,
        confirmed or dismissed). "confirm" / "dismiss" (suggestion_id): the
        source's owner or an Admin decides. A steward grants no access."""

        return tools.stewardship(
            knowledge_base, action, source_name, path, suggestion_id, status, principal
        )
