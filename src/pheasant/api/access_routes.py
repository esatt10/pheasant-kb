"""Access over HTTP: who has it, granting, revoking, connecting an organization.

One router per plane. Every handler parses the request and calls
`services.access`; MCP's ``list_access`` / ``grant_access`` / ``revoke_access``
/ ``connect_organization`` / ``disconnect_organization`` call the same
functions; ``/access/disabled`` and ``/access/sessions`` are
``services.offboarding``, behind MCP ``offboarding``.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel, Field

from pheasant.services import access, offboarding


class GrantBody(BaseModel):
    role: str
    email: str | None = None
    subject: str | None = None
    organization: str | None = None
    display_name: str | None = None


class DisableBody(BaseModel):
    person: str
    display_name: str | None = None


class SessionBody(BaseModel):
    session_hours: int | None = None
    session_idle_minutes: int | None = None


class OrganizationBody(BaseModel):
    tenant_id: str
    name: str | None = None
    domains: list[str] = Field(default_factory=list)
    default_role: str | None = None


def register_access_routes(app: FastAPI, *, services: Any) -> None:
    @app.get(
        "/access",
        description=(
            "People with access, the roles the caller may grant, and the\n"
            "connected organizations. A Contributor sees their own organization."
        ),
    )
    def list_access() -> dict:
        """People with access, the roles the caller may grant, and the
        connected organizations. A Contributor sees their own organization."""

        return access.list_access(services)

    @app.post(
        "/access/grants",
        description=(
            "Give a person a role by sign-in name. An Admin grants any role; a\n"
            "Contributor grants Contributor or Reader (``ACCESS_ROLE_NOT_GRANTABLE``\n"
            "otherwise)."
        ),
    )
    def grant_access(body: GrantBody) -> dict:
        """Give a person a role by sign-in name. An Admin grants any role; a
        Contributor grants Contributor or Reader (``ACCESS_ROLE_NOT_GRANTABLE``
        otherwise)."""

        return access.grant_access(
            services,
            access.GrantRequest(
                role=body.role,
                email=body.email,
                subject=body.subject,
                organization=body.organization,
                display_name=body.display_name,
            ),
        )

    @app.delete(
        "/access/grants/{grant_id}",
        description="Remove a grant. The person's sessions and keys stop within seconds.",
    )
    def revoke_access(grant_id: str) -> dict:
        """Remove a grant. The person's sessions and keys stop within seconds."""

        return access.revoke_access(services, grant_id=grant_id)

    @app.post(
        "/access/organizations",
        description=(
            "Connect a customer's Microsoft Entra tenant (Admin). Returns the\n"
            "link its directory admin approves the app with, and its sign-in link."
        ),
    )
    def connect_organization(body: OrganizationBody) -> dict:
        """Connect a customer's Microsoft Entra tenant (Admin). Returns the
        link its directory admin approves the app with, and its sign-in link."""

        return access.connect_organization(
            services,
            access.OrganizationRequest(
                tenant_id=body.tenant_id,
                name=body.name,
                domains=list(body.domains),
                default_role=body.default_role,
            ),
        )

    @app.delete(
        "/access/organizations/{tenant_id}",
        description="Disconnect an organization and remove its people's grants (Admin).",
    )
    def disconnect_organization(tenant_id: str) -> dict:
        """Disconnect an organization and remove its people's grants (Admin)."""

        return access.disconnect_organization(services, tenant_id)

    @app.get(
        "/access/disabled",
        description=(
            "People whose access was withdrawn, by an Admin or by the identity\n"
            "provider (SCIM ``active: false``, or a disabled Entra account), and the\n"
            "session limits in force (Admin)."
        ),
    )
    def list_disabled() -> dict:
        """People whose access was withdrawn, by an Admin or by the identity
        provider (SCIM ``active: false``, or a disabled Entra account), and the
        session limits in force (Admin)."""

        return offboarding.list_disabled(services)

    @app.post(
        "/access/disabled",
        description=(
            "Withdraw a person's access by sign-in address or object id: every\n"
            "session, key and MCP token they hold is revoked at once (Admin)."
        ),
    )
    def disable_person(body: DisableBody) -> dict:
        """Withdraw a person's access by sign-in address or object id: every
        session, key and MCP token they hold is revoked at once (Admin)."""

        return offboarding.disable_person(
            services, person=body.person, display_name=body.display_name
        )

    @app.delete(
        "/access/disabled/{person}",
        description="Lift a withdrawal. The person signs in again (Admin).",
    )
    def enable_person(person: str) -> dict:
        """Lift a withdrawal. The person signs in again (Admin)."""

        return offboarding.enable_person(services, person=person)

    @app.get(
        "/access/sessions",
        description="How long a sign-in session lasts, and how long it may sit idle.",
    )
    def describe_sessions() -> dict:
        """How long a sign-in session lasts, and how long it may sit idle."""

        return offboarding.describe_sessions(services)

    @app.put(
        "/access/sessions",
        description="Shorten sessions below the configuration's limits; 0 returns one to it.",
    )
    def set_sessions(body: SessionBody) -> dict:
        """Shorten sessions below the configuration's limits; 0 returns one to it."""

        return offboarding.set_sessions(
            services,
            session_hours=body.session_hours,
            session_idle_minutes=body.session_idle_minutes,
        )
