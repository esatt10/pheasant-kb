from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel, Field

from pheasant.services import fleet


class CreateBody(BaseModel):
    name: str
    description: str = ""
    admins: list[str] = Field(default_factory=list)


class CapacityBody(BaseModel):
    quantity: int = 1
    reason: str = ""
    kind: str = "slots"


class ResolveBody(BaseModel):
    status: str
    note: str = ""


def register_fleet_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/fleet",
        description=(
            "The knowledge bases the caller administers, how many slots are free,\n"
            "and their capacity requests. The operator sees every slot, with usage."
        ),
    )
    def list_fleet() -> dict:
        return fleet.describe(services)

    @app.post(
        "/fleet/knowledge-bases",
        description=(
            "Claim a free slot for a new knowledge base (Admin). The caller, and\n"
            "anyone in ``admins``, becomes its Admin. ``409 FLEET_NO_CAPACITY`` when\n"
            "no slot is free."
        ),
    )
    def create_knowledge_base(body: CreateBody) -> dict:
        return fleet.create_knowledge_base(
            services, name=body.name, description=body.description, admins=list(body.admins)
        )

    @app.post(
        "/fleet/requests",
        description="Ask the operator for more knowledge-base slots, or more room here.",
    )
    def request_capacity(body: CapacityBody) -> dict:
        return fleet.request_capacity(
            services, quantity=body.quantity, reason=body.reason, kind=body.kind
        )

    @app.patch(
        "/fleet/requests/{request_id}",
        description="Record the operator's answer to a capacity request. Provisions nothing.",
    )
    def resolve_request(request_id: str, body: ResolveBody) -> dict:
        return fleet.resolve_request(services, request_id, status=body.status, note=body.note)
