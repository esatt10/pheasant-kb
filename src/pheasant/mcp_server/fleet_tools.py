from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class FleetTools:
    services: Any
    config: Any
    state: Any
    engine: Any
    _remote_graph: bool

    def _remove_source(self, source_name: str) -> dict:
        if not self._remote_graph:
            self.engine.remove_source(source_name)
            return {"status": "removed", "source_name": source_name}
        self.state.set_source_enabled(source_name, False, "removal_queued")
        task = self._publish_sync(source_name, "incremental", operation="delete_source")
        self.state.mark_source_removed(source_name)
        return {
            "status": "removal_queued",
            "source_name": source_name,
            "queued_tasks": [task["task_id"]],
        }

    def list_fleet(self) -> dict:
        from pheasant.services import fleet

        return fleet.describe(self.services)

    def create_knowledge_base(
        self,
        name: str,
        description: str = "",
        admins: list[str] | None = None,
        placement: str = "auto",
        ttl_days: int | None = None,
        visibility: str = "everyone",
        template: str = "empty",
        copy_from: str | None = None,
        sources: list[str] | None = None,
        workspace: str | None = None,
    ) -> dict:
        from pheasant.services import fleet, knowledge_bases

        if placement not in {"auto", "pool", "slot"}:
            raise ValueError("placement is auto, pool or slot")
        if placement == "slot" or (placement == "auto" and self.config.fleet.enabled):
            return fleet.create_knowledge_base(
                self.services, name=name, description=description, admins=list(admins or [])
            )
        created = knowledge_bases.create(
            self.services,
            knowledge_bases.CreateRequest(
                name=name,
                description=description or None,
                ttl_days=ttl_days,
                visibility=visibility,
                template=template,
                copy_from=copy_from,
                sources=list(sources or []),
                workspace=workspace,
                actor="mcp",
                transport="mcp",
            ),
        )
        return {"placement": "pool", "knowledge_base": created}

    def manage_knowledge_base(
        self,
        knowledge_base: str,
        action: str,
        ttl_days: int | None = None,
        pinned: bool | None = None,
        description: str | None = None,
        visibility: str | None = None,
        member: str | None = None,
        confirm: str | None = None,
        owner: str | None = None,
        add_members: list[str] | None = None,
        remove_members: list[str] | None = None,
        acknowledge_dependents: bool = False,
        source: str | None = None,
        place: str | None = None,
        pack: dict[str, Any] | None = None,
        name: str | None = None,
    ) -> dict:
        from pheasant.services import (
            asking_first,
            kb_access,
            kb_members,
            pack_attach,
            pack_versions,
            served_manage,
        )
        from pheasant.services import knowledge_bases as kbs

        if action == "remove_now":
            asking_first.person_only(self.services, "mcp")
        if action in served_manage.ACTIONS:
            return served_manage.manage(self.services, knowledge_base, action, dict(pack or {}))
        kb_id = self.services.knowledge_base(knowledge_base)
        actions = {
            "describe": lambda: kbs.describe(self.services, kb_id),
            "archive": lambda: kbs.archive(self.services, kb_id),
            "restore": lambda: kbs.restore(self.services, kb_id),
            "removal_impact": lambda: kbs.removal_impact(self.services, kb_id),
            "remove": lambda: (
                asking_first.base(self.services, kb_id)
                or kbs.schedule_purge(self.services, kb_id, acknowledge_dependents)
            ),
            "cancel_removal": lambda: kbs.cancel_purge(self.services, kb_id),
            "remove_now": lambda: kbs.remove_now(
                self.services, kb_id, confirm, self._remove_source, acknowledge_dependents
            ),
            "members": lambda: kb_members.list_members(self.services, kb_id),
            "add_member": lambda: kb_members.add_member(self.services, kb_id, member or ""),
            "remove_member": lambda: kb_members.remove_member(self.services, kb_id, member or ""),
            "access": lambda: kb_access.access_of(self.services, kb_id),
            "set_access": lambda: kb_access.set_access(
                self.services,
                kb_id,
                kb_access.AccessChange(
                    visibility=visibility,
                    owner=owner,
                    add_members=list(add_members or []),
                    remove_members=list(remove_members or []),
                ),
            ),
            "attach_source": lambda: pack_attach.attach(
                self.services, pack_attach.request_for(source or "", place, kb_id)
            ),
            "confirm_source": lambda: pack_attach.confirm(self.services, source or "", kb_id),
            "update": lambda: kbs.update(
                self.services,
                kb_id,
                kbs.UpdateRequest(
                    name=name,
                    description=description,
                    ttl_days=ttl_days,
                    visibility=visibility,
                    pinned=pinned,
                ),
            ),
        }
        if action in pack_versions.MANAGED:
            return pack_versions.manage(
                self.services, self.jobs, kb_id, action, source, dict(pack or {})
            )
        if action not in actions:
            known = [*actions, *pack_versions.MANAGED, *served_manage.ACTIONS]
            raise ValueError(f"action is one of {', '.join(known)}")
        return {"knowledge_base": actions[action]()}

    def request_capacity(self, quantity: int = 1, reason: str = "", kind: str = "slots") -> dict:
        from pheasant.services import fleet

        return fleet.request_capacity(self.services, quantity=quantity, reason=reason, kind=kind)

    def resolve_capacity_request(self, request_id: str, status: str, note: str = "") -> dict:
        from pheasant.services import fleet

        return fleet.resolve_request(self.services, request_id, status=status, note=note)


def register_fleet_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["list_fleet"])
    @anticipated
    def list_fleet() -> dict:
        return tools.list_fleet()

    @mcp.tool(description=TOOLS["create_knowledge_base"])
    @anticipated
    def create_knowledge_base(
        name: str,
        description: str = "",
        admins: list[str] | None = None,
        placement: str = "auto",
        ttl_days: int | None = None,
        visibility: str = "everyone",
        template: str = "empty",
        copy_from: str | None = None,
        sources: list[str] | None = None,
        workspace: str | None = None,
    ) -> dict:
        return tools.create_knowledge_base(
            name,
            description,
            admins,
            placement,
            ttl_days,
            visibility,
            template,
            copy_from,
            sources,
            workspace,
        )

    @mcp.tool(description=TOOLS["manage_knowledge_base"])
    @anticipated
    def manage_knowledge_base(
        knowledge_base: str,
        action: str,
        ttl_days: int | None = None,
        pinned: bool | None = None,
        description: str | None = None,
        visibility: str | None = None,
        member: str | None = None,
        confirm: str | None = None,
        owner: str | None = None,
        add_members: list[str] | None = None,
        remove_members: list[str] | None = None,
        acknowledge_dependents: bool = False,
        source: str | None = None,
        place: str | None = None,
        pack: dict[str, Any] | None = None,
        name: str | None = None,
    ) -> dict:
        return tools.manage_knowledge_base(
            knowledge_base,
            action,
            ttl_days,
            pinned,
            description,
            visibility,
            member,
            confirm,
            owner,
            add_members,
            remove_members,
            acknowledge_dependents,
            source,
            place,
            pack,
            name,
        )

    @mcp.tool(description=TOOLS["request_capacity"])
    @anticipated
    def request_capacity(quantity: int = 1, reason: str = "", kind: str = "slots") -> dict:
        return tools.request_capacity(quantity, reason, kind)

    @mcp.tool(description=TOOLS["resolve_capacity_request"])
    @anticipated
    def resolve_capacity_request(request_id: str, status: str, note: str = "") -> dict:
        return tools.resolve_capacity_request(request_id, status, note)
