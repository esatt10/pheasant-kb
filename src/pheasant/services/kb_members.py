from __future__ import annotations

from typing import Any

from pheasant.persistence import access_grants
from pheasant.services import ServiceContext, audit, kb_scope
from pheasant.services.errors import InvalidRequest

MEMBER = "member"


def _row(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    from pheasant.services.knowledge_bases import _require_pooled

    return _require_pooled(context, kb_id)


def _shape(row: dict[str, Any], kb_id: str, owner: str | None) -> dict[str, Any]:
    return {
        "member": row.get("email"),
        "display_name": row.get("display_name") or row.get("email"),
        "added_by": row.get("granted_by"),
        "added_at": row.get("granted_at"),
        "knowledge_base": kb_id,
        "kind": "group" if str(row.get("email") or "").startswith("group:") else "person",
        "owner": bool(owner) and str(owner).lower() == str(row.get("email") or "").lower(),
    }


def list_members(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    row = _row(context, kb_id)
    owner = row.get("owner")
    members = [
        _shape(grant, kb_id, owner)
        for grant in access_grants.rows(context.state, kb_id)
        if grant["kind"] == MEMBER
    ]
    if owner and not any(member["owner"] for member in members):
        members.insert(
            0,
            {
                "member": owner,
                "display_name": owner,
                "owner": True,
                "kind": "person",
                "knowledge_base": kb_id,
                "added_by": None,
                "added_at": None,
            },
        )
    return {
        "knowledge_base": kb_id,
        "visibility": row.get("visibility"),
        "members": members,
        "count": len(members),
    }


def _member_key(member: str) -> str:
    key = " ".join((member or "").split()).lower()
    if key.startswith("group:"):
        if len(key) > 6 and len(key) <= 320:
            return key
        raise InvalidRequest("name a group as 'group:<name>', e.g. 'group:finance'")
    if not key or len(key) > 320 or " " in key:
        raise InvalidRequest(
            "name a member by sign-in name or email ('dana@example.com'), "
            "or a group as 'group:<name>'"
        )
    return key


def add_member(
    context: ServiceContext, kb_id: str, member: str, display_name: str | None = None
) -> dict[str, Any]:
    from pheasant.services.knowledge_bases import _actor, _require_manager

    row = _row(context, kb_id)
    _require_manager(row)
    key = _member_key(member)
    access_grants.upsert(
        context.state,
        kb_id=kb_id,
        kind=MEMBER,
        tenant_id="",
        key=key,
        role=None,
        granted_by=_actor() or "local",
        email=key,
        display_name=display_name,
    )
    kb_scope.invalidate()
    audit.record(
        context.state,
        "knowledge_base.member_added",
        "knowledge_base",
        kb_id,
        knowledge_base=kb_id,
        details={"member": key},
    )
    return list_members(context, kb_id)


def remove_member(context: ServiceContext, kb_id: str, member: str) -> dict[str, Any]:
    from pheasant.services.knowledge_bases import _require_manager

    row = _row(context, kb_id)
    _require_manager(row)
    key = _member_key(member)
    removed = access_grants.delete(
        context.state, kb_id, access_grants.grant_id(kb_id, MEMBER, "", key)
    )
    kb_scope.invalidate()
    if removed:
        audit.record(
            context.state,
            "knowledge_base.member_removed",
            "knowledge_base",
            kb_id,
            knowledge_base=kb_id,
            details={"member": key},
        )
    result = list_members(context, kb_id)
    result["removed"] = removed
    return result
