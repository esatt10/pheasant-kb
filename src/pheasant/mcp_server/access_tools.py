from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class AccessTools:
    services: Any

    def list_access(self) -> dict:
        from pheasant.services import access

        return access.list_access(self.services)

    def grant_access(
        self,
        email: str,
        role: str,
        organization: str | None = None,
        display_name: str | None = None,
    ) -> dict:
        from pheasant.services import access

        return access.grant_access(
            self.services,
            access.GrantRequest(
                role=role, email=email, organization=organization, display_name=display_name
            ),
        )

    def revoke_access(self, email: str, organization: str | None = None) -> dict:
        from pheasant.services import access

        return access.revoke_access(self.services, email=email, organization=organization)

    def connect_organization(
        self,
        tenant_id: str,
        name: str | None = None,
        domains: list[str] | None = None,
        default_role: str | None = None,
        workspace: str | None = None,
    ) -> dict:
        from pheasant.services import access

        return access.connect_organization(
            self.services,
            access.OrganizationRequest(
                tenant_id=tenant_id,
                name=name,
                domains=list(domains or []),
                default_role=default_role,
                workspace=workspace,
            ),
        )

    def disconnect_organization(self, tenant_id: str) -> dict:
        from pheasant.services import access

        return access.disconnect_organization(self.services, tenant_id)

    def offboarding(
        self,
        action: str = "list",
        person: str | None = None,
        session_hours: int | None = None,
        session_idle_minutes: int | None = None,
    ) -> dict:
        from pheasant.services import offboarding
        from pheasant.services.errors import InvalidRequest

        if action == "list":
            return offboarding.list_disabled(self.services)
        if action == "sessions":
            if session_hours is None and session_idle_minutes is None:
                return offboarding.describe_sessions(self.services)
            return offboarding.set_sessions(
                self.services,
                session_hours=session_hours,
                session_idle_minutes=session_idle_minutes,
            )
        if action in {"disable", "enable"} and not person:
            raise InvalidRequest(f"{action} needs person (a sign-in address or object id)")
        if action == "disable":
            return offboarding.disable_person(self.services, person=str(person))
        if action == "enable":
            return offboarding.enable_person(self.services, person=str(person))
        raise InvalidRequest("action is list, disable, enable or sessions")

    def workspaces(
        self,
        action: str = "current",
        workspace_id: str | None = None,
        name: str | None = None,
        tenant_id: str | None = None,
        home_kb: str | None = None,
        status: str | None = None,
    ) -> dict:
        from pheasant.services import workspaces
        from pheasant.services.errors import InvalidRequest

        if action == "current":
            return workspaces.current(self.services)
        if action == "list":
            return workspaces.list_workspaces(self.services)
        if action in {"describe", "create", "update", "place"} and not workspace_id:
            raise InvalidRequest(f"{action} needs workspace_id")
        if action == "describe":
            return workspaces.describe(self.services, str(workspace_id))
        if action == "create":
            return workspaces.create(
                self.services,
                str(workspace_id),
                name=name or "",
                tenant_id=tenant_id,
                home_kb=home_kb,
                actor="mcp",
            )
        if action == "update":
            return workspaces.update(
                self.services,
                str(workspace_id),
                name=name,
                tenant_id=tenant_id,
                home_kb=home_kb,
                status=status,
            )
        if action == "place":
            return workspaces.place(self.services, str(workspace_id), tenant_id)
        raise InvalidRequest("action is current, list, describe, create, update or place")


def register_access_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["list_access"])
    @anticipated
    def list_access() -> dict:
        return tools.list_access()

    @mcp.tool(description=TOOLS["grant_access"])
    @anticipated
    def grant_access(
        email: str,
        role: str,
        organization: str | None = None,
        display_name: str | None = None,
    ) -> dict:
        return tools.grant_access(email, role, organization, display_name)

    @mcp.tool(description=TOOLS["revoke_access"])
    @anticipated
    def revoke_access(email: str, organization: str | None = None) -> dict:
        return tools.revoke_access(email, organization)

    @mcp.tool(description=TOOLS["connect_organization"])
    @anticipated
    def connect_organization(
        tenant_id: str,
        name: str | None = None,
        domains: list[str] | None = None,
        default_role: str | None = None,
        workspace: str | None = None,
    ) -> dict:
        return tools.connect_organization(tenant_id, name, domains, default_role, workspace)

    @mcp.tool(description=TOOLS["disconnect_organization"])
    @anticipated
    def disconnect_organization(tenant_id: str) -> dict:
        return tools.disconnect_organization(tenant_id)

    @mcp.tool(description=TOOLS["offboarding"])
    @anticipated
    def offboarding(
        action: str = "list",
        person: str | None = None,
        session_hours: int | None = None,
        session_idle_minutes: int | None = None,
    ) -> dict:
        return tools.offboarding(action, person, session_hours, session_idle_minutes)

    @mcp.tool(description=TOOLS["workspaces"])
    @anticipated
    def workspaces(
        action: str = "current",
        workspace_id: str | None = None,
        name: str | None = None,
        tenant_id: str | None = None,
        home_kb: str | None = None,
        status: str | None = None,
    ) -> dict:
        return tools.workspaces(action, workspace_id, name, tenant_id, home_kb, status)
