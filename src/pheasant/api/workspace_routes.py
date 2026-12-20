from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel

from pheasant.services import workspaces


class WorkspaceBody(BaseModel):
    workspace_id: str
    name: str | None = None
    tenant_id: str | None = None
    home_kb: str | None = None
    unit: str | None = None


class WorkspacePlacement(BaseModel):
    workspace_id: str
    tenant_id: str | None = None


class WorkspaceUpdate(BaseModel):
    name: str | None = None
    tenant_id: str | None = None
    home_kb: str | None = None
    status: str | None = None


def register_workspace_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/workspaces/current",
        description="The company workspace this request is served in, and its knowledge bases.",
    )
    def current_workspace() -> dict:
        return workspaces.current(services)

    @app.get(
        "/workspaces",
        description=(
            "The region's workspaces. A caller outside the operator pool sees only its own."
        ),
    )
    def list_workspaces() -> dict:
        return workspaces.list_workspaces(services)

    @app.get("/workspaces/{workspace_id}", description="One workspace and what it holds.")
    def describe_workspace(workspace_id: str) -> dict:
        return workspaces.describe(services, workspace_id)

    @app.post(
        "/workspaces",
        description=(
            "Create a workspace (operator admin). tenant_id binds one Entra tenant to it."
        ),
    )
    def create_workspace(body: WorkspaceBody) -> dict:
        return workspaces.create(
            services,
            body.workspace_id,
            name=body.name or "",
            tenant_id=body.tenant_id,
            home_kb=body.home_kb,
            unit=body.unit,
            actor="http",
        )

    @app.patch(
        "/workspaces/{workspace_id}",
        description="Rename, rebind, set the home knowledge base or suspend (operator admin).",
    )
    def update_workspace(workspace_id: str, body: WorkspaceUpdate) -> dict:
        return workspaces.update(
            services,
            workspace_id,
            name=body.name,
            tenant_id=body.tenant_id,
            home_kb=body.home_kb,
            status=body.status,
        )

    @app.post(
        "/workspaces/placement",
        description=(
            "Choose the fleet region a new workspace belongs in (operator admin), filling "
            "one region to fleet.unit_capacity before the next."
        ),
    )
    def place_workspace(body: WorkspacePlacement) -> dict:
        return workspaces.place(services, body.workspace_id, body.tenant_id)
