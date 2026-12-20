from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, Query, Response
from pydantic import BaseModel

from pheasant.services import audit, kb_members, stewardship, team, verification


class OwnerBody(BaseModel):
    owner: str | None = None
    knowledge_base: str | None = None


class MemberBody(BaseModel):
    member: str
    display_name: str | None = None


class StewardDecision(BaseModel):
    action: str
    knowledge_base: str | None = None


class VerifyBody(BaseModel):
    days: int | None = 90
    principal: str | None = None


def _filters(**values: Any) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value}


def register_team_routes(
    app: FastAPI, *, services: Any, start_sync: Callable[[str], dict[str, Any]]
) -> None:
    @app.put(
        "/sources/{name}/owner",
        description="Hand a source to someone (its current owner, or an Admin).",
    )
    def set_source_owner(name: str, body: OwnerBody) -> dict:
        return team.set_owner(services, name, body.owner, body.knowledge_base)

    @app.get(
        "/sources/{name}/stewardship",
        description=(
            "Who added the source's documents, their owners where they came from,\n"
            "and its stewards (suggested, confirmed, dismissed)."
        ),
    )
    def source_stewardship(name: str, knowledge_base: str | None = None) -> dict:
        return stewardship.describe_source(services, name, knowledge_base)

    @app.get(
        "/documents/stewardship",
        description="One document's attribution and its newest contributions.",
    )
    def document_stewardship(
        source_name: str,
        path: str,
        knowledge_base: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = Query(default=None),
    ) -> dict:
        return stewardship.document(
            services, source_name, path, knowledge_base, principal, principal_groups
        )

    @app.get("/stewardship/suggestions")
    def steward_suggestions(
        status: str | None = "suggested",
        source_name: str | None = None,
        knowledge_base: str | None = None,
        limit: int = 100,
    ) -> dict:
        return stewardship.list_suggestions(services, status, source_name, knowledge_base, limit)

    @app.post(
        "/stewardship/suggestions/{suggestion_id}",
        description=(
            "Confirm or dismiss a suggested steward (the source's owner, or an\n"
            "Admin). A steward is who questions are routed to; it grants nothing."
        ),
    )
    def decide_steward(suggestion_id: str, body: StewardDecision) -> dict:
        return stewardship.decide(services, suggestion_id, body.action, body.knowledge_base)

    @app.post(
        "/sources/{name}/permissions/refresh",
        description=(
            "Re-read who may open each file, as a job: an incremental sync, so\n"
            "unchanged files are not read again and only their sharing is rewritten."
        ),
    )
    def refresh_permissions(name: str, knowledge_base: str | None = None) -> dict:
        answer = team.permission_refresh(services, name, knowledge_base)
        return {**answer, **start_sync(answer["source"])}

    @app.get("/knowledge-bases/{kb_id}/members")
    def list_members(kb_id: str) -> dict:
        return kb_members.list_members(services, kb_id)

    @app.post(
        "/knowledge-bases/{kb_id}/members",
        description="Add a person to a team space (its owner or an Admin).",
    )
    def add_member(kb_id: str, body: MemberBody) -> dict:
        return kb_members.add_member(services, kb_id, body.member, body.display_name)

    @app.delete("/knowledge-bases/{kb_id}/members/{member}")
    def remove_member(kb_id: str, member: str) -> dict:
        return kb_members.remove_member(services, kb_id, member)

    @app.post(
        "/watches/{watch_id}/verify",
        description=(
            'Vouch for a watched question\'s answer. It lapses to "needs re-check"\n'
            "when the evidence changes, and never decides who may read it."
        ),
    )
    def verify(watch_id: str, body: VerifyBody) -> dict:
        return verification.verify(services, watch_id, body.days, body.principal)

    @app.delete("/watches/{watch_id}/verify")
    def unverify(watch_id: str, principal: str | None = None) -> dict:
        return verification.unverify(services, watch_id, principal)

    @app.get("/verifications", description="Verified answers, the ones needing a re-check first.")
    def list_verifications(state: str | None = None, limit: int = 100) -> dict:
        return verification.list_verifications(services, state=state, limit=limit)

    @app.get("/audit", description="Who did what, newest first (Admins). ``before`` pages back.")
    def list_audit(
        actor: str | None = None,
        action: str | None = None,
        action_prefix: str | None = None,
        entity_type: str | None = None,
        entity_id: str | None = None,
        knowledge_base: str | None = None,
        via: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 100,
        before: str | None = None,
    ) -> dict:
        return audit.list_events(
            services.state,
            limit=limit,
            before=before,
            **_filters(
                actor=actor,
                action=action,
                action_prefix=action_prefix,
                entity_type=entity_type,
                entity_id=entity_id,
                knowledge_base=knowledge_base,
                via=via,
                since=since,
                until=until,
            ),
        )

    @app.get("/audit/export", description="The matching events as one CSV or JSON Lines file.")
    def export_audit(
        format: str = "csv",
        actor: str | None = None,
        action: str | None = None,
        action_prefix: str | None = None,
        entity_type: str | None = None,
        knowledge_base: str | None = None,
        since: str | None = None,
        until: str | None = None,
    ) -> Response:
        answer = audit.export_events(
            services.state,
            format=format,
            **_filters(
                actor=actor,
                action=action,
                action_prefix=action_prefix,
                entity_type=entity_type,
                knowledge_base=knowledge_base,
                since=since,
                until=until,
            ),
        )
        return Response(
            content=answer["content"],
            media_type=answer["media_type"],
            headers={
                "Content-Disposition": f'attachment; filename="{answer["filename"]}"',
                "X-Pheasant-Truncated": "true" if answer["truncated"] else "false",
            },
        )
