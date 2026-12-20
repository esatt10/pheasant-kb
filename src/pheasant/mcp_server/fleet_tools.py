"""The fleet of knowledge bases over MCP.

A mixin plus a registration function, like ``access_tools.py``. Adapters over
`services.fleet`, the operations behind ``/fleet*``.
"""

from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class FleetTools:
    """``services.fleet`` adapters. Parse, call, return."""

    services: Any
    config: Any
    state: Any
    engine: Any
    _remote_graph: bool

    def _remove_source(self, source_name: str) -> dict:
        """Remove one source the way ``DELETE /sources/{name}`` does.

        A process that holds the graph removes it here; a serving replica,
        whose graph is another process's, disables the source and publishes
        a ``delete_source`` task for the indexer, as the HTTP route does.
        """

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
    ) -> dict:
        from pheasant.services import kb_access, kb_members
        from pheasant.services import knowledge_bases as kbs

        kb_id = self.services.knowledge_base(knowledge_base)
        actions = {
            "describe": lambda: kbs.describe(self.services, kb_id),
            "archive": lambda: kbs.archive(self.services, kb_id),
            "restore": lambda: kbs.restore(self.services, kb_id),
            "removal_impact": lambda: kbs.removal_impact(self.services, kb_id),
            "remove": lambda: kbs.schedule_purge(self.services, kb_id, acknowledge_dependents),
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
            "update": lambda: kbs.update(
                self.services,
                kb_id,
                kbs.UpdateRequest(
                    description=description,
                    ttl_days=ttl_days,
                    visibility=visibility,
                    pinned=pinned,
                ),
            ),
        }
        if action not in actions:
            raise ValueError(f"action is one of {', '.join(actions)}")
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
        """List the knowledge bases you administer in this fleet and its capacity.

        ``capacity.free`` is how many more knowledge bases can be created now
        without the operator provisioning anything. ``knowledge_bases`` gives
        each one's name, address, admins and size against its ceiling; the
        region's operator also sees unclaimed slots and each knowledge base's
        last thirty days of usage. ``requests`` are capacity requests and
        their answers. FLEET_NOT_ENABLED means this region stands alone."""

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
    ) -> dict:
        """Create a knowledge base.

        ``placement: pool`` (default outside a fleet) makes one on this
        region's resources at once; pass its id as ``knowledge_base`` to any
        tool. ``ttl_days`` archives it after that many days (0 never);
        ``visibility: owner`` hides it; ``template: copy`` + ``copy_from``
        copies another's sources; ``sources``: paths or URLs to add.
        ``placement: slot`` claims a fleet slot (Admin, with ``admins``);
        FLEET_NO_CAPACITY: call request_capacity."""

        return tools.create_knowledge_base(
            name, description, admins, placement, ttl_days, visibility, template, copy_from, sources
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
    ) -> dict:
        """Describe or change a knowledge base made on this region.

        ``action``: describe; removal_impact; archive (read-only); restore; remove (after a
        grace period; cancel_removal undoes it); remove_now (admin, no grace,
        ``confirm`` its id); update (the other fields;
        ``visibility`` everyone, owner or members); members, add_member and
        remove_member (``member``: a sign-in name or email) for a team space;
        access; set_access (visibility, owner, add_/remove_members at once).
        Removal requires ``acknowledge_dependents`` when compositions depend on it."""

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
        )

    @mcp.tool(description=TOOLS["request_capacity"])
    @anticipated
    def request_capacity(quantity: int = 1, reason: str = "", kind: str = "slots") -> dict:
        """Ask the region's operator for more capacity (Admin only).

        ``kind`` is "slots" (``quantity`` more knowledge bases) or "storage"
        (``quantity`` more gigabytes for this one). This files a request the
        operator answers; nothing is provisioned by calling it. Say why in
        ``reason``. Follow it in list_fleet."""

        return tools.request_capacity(quantity, reason, kind)

    @mcp.tool(description=TOOLS["resolve_capacity_request"])
    @anticipated
    def resolve_capacity_request(request_id: str, status: str, note: str = "") -> dict:
        """Record the operator's answer to a capacity request: ``status`` is
        approved, declined or fulfilled. Only the region's operator may; it
        records a decision and provisions nothing."""

        return tools.resolve_capacity_request(request_id, status, note)
