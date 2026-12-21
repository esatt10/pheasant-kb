from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class TeamTools:
    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def start_sync_source(self, knowledge_base: str, source_name: str) -> dict:  # pragma: no cover
        raise NotImplementedError

    def default_knowledge_base(
        self,
        knowledge_base: str | None = None,
        create: bool = False,
        name: str | None = None,
        visibility: str | None = None,
    ) -> dict:
        from pheasant.services import default_kb

        if not knowledge_base and not create:
            return default_kb.describe(self.services)
        return default_kb.set_default(
            self.services,
            default_kb.DefaultRequest(
                knowledge_base=knowledge_base, create=create, name=name, visibility=visibility
            ),
        )

    def set_visibility(  # noqa: PLR0913 - one argument per target field
        self,
        target: str,
        visibility: str | None = None,
        knowledge_base: str | None = None,
        source: str | None = None,
        path: str | None = None,
        private: bool | None = None,
    ) -> dict:
        from pheasant.services import private_visibility

        return private_visibility.set_visibility(
            self.services,
            private_visibility.VisibilityRequest(
                target=target,
                visibility=visibility,
                knowledge_base=knowledge_base,
                source=source,
                path=path,
                private=private,
            ),
        )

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
    @mcp.tool(description=TOOLS["default_knowledge_base"])
    @anticipated
    def default_knowledge_base(
        knowledge_base: str | None = None,
        create: bool = False,
        name: str | None = None,
        visibility: str | None = None,
    ) -> dict:
        return tools.default_knowledge_base(knowledge_base, create, name, visibility)

    @mcp.tool(description=TOOLS["set_visibility"])
    @anticipated
    def set_visibility(  # noqa: PLR0913 - one argument per target field
        target: str,
        visibility: str | None = None,
        knowledge_base: str | None = None,
        source: str | None = None,
        path: str | None = None,
        private: bool | None = None,
    ) -> dict:
        return tools.set_visibility(target, visibility, knowledge_base, source, path, private)

    @mcp.tool(description=TOOLS["set_source_owner"])
    @anticipated
    def set_source_owner(knowledge_base: str, source_name: str, owner: str | None = None) -> dict:
        return tools.set_source_owner(knowledge_base, source_name, owner)

    @mcp.tool(description=TOOLS["refresh_source_permissions"])
    @anticipated
    def refresh_source_permissions(knowledge_base: str, source_name: str) -> dict:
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
        return tools.verify_answer(knowledge_base, watch_id, days, remove, principal)

    @mcp.tool(description=TOOLS["list_verifications"])
    @anticipated
    def list_verifications(knowledge_base: str, state: str | None = None, limit: int = 100) -> dict:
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
        return tools.stewardship(
            knowledge_base, action, source_name, path, suggestion_id, status, principal
        )
