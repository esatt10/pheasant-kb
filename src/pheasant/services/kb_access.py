"""Who can open each knowledge base, read and set in one place.

A region can hold several knowledge bases (its own and pooled ones), and who
can open each was spread over three places: a pooled one's ``visibility``
(`knowledge_bases.update`), its members (`kb_members`), and its owner, which
nothing could change. Answering "who can see kb-shared?" meant reading all
three, and a space set to *members only* with no members, or owned by the
shared API token (which nobody signs in as), looked fine while only Admins
could open it.

:func:`access_map` reads the whole picture at once: every knowledge base the
caller can see, who can open it in words, its owner and members, and a
warning where the setting does not do what it looks like it does; for an
Admin also each person the region knows and which knowledge bases they can
open. :func:`set_access` changes visibility, owner and members in one call,
checking everything before it writes anything. Both are what the Admin
page's Access view, ``GET /knowledge-bases/access``, ``PUT
/knowledge-bases/{kb}/access`` and MCP ``list_knowledge_bases(access=True)``
/ ``manage_knowledge_base(action="set_access")`` call.

Nothing here is a new rule: who may open a knowledge base is still
`kb_scope.visible`, and what a person may do inside one is still their region
role. The region's own (configured) knowledge base is opened by everyone the
region admits, so its access is the region's (`services/access.py`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pheasant.persistence import access_grants
from pheasant.security.authorization import allowed
from pheasant.security.identity import SHARED_TOKEN_PRINCIPAL, current_identity
from pheasant.services import ServiceContext, audit, kb_members, kb_scope
from pheasant.services.errors import InvalidRequest

VISIBILITY_WORDS = {
    "everyone": "Everyone with access to this region",
    "members": "Its owner, its members and the region's Admins",
    "owner": "Only its owner and the region's Admins",
}


@dataclass(frozen=True)
class AccessChange:
    """One knowledge base's access, changed together. ``None`` leaves a part as it is."""

    visibility: str | None = None
    #: A sign-in name or email to hand the knowledge base to.
    owner: str | None = None
    add_members: list[str] = field(default_factory=list)
    remove_members: list[str] = field(default_factory=list)


def _can_change(row: dict[str, Any]) -> bool:
    """`knowledge_bases._require_manager`, as a yes or no rather than a refusal."""

    if not allowed("sources.manage"):
        return False
    identity = current_identity()
    actor = identity.principal if identity is not None else None
    owner = str(row.get("owner") or "")
    return not owner or not actor or actor.lower() == owner.lower() or allowed("security.manage")


def _warnings(visibility: str, owner: str | None, members: list[dict[str, Any]]) -> list[str]:
    """Where a setting does not do what it reads as doing."""

    out: list[str] = []
    owned_by_token = (owner or "").lower() == SHARED_TOKEN_PRINCIPAL
    others = members
    if visibility == "owner" and (not owner or owned_by_token):
        out.append(
            "Nobody signs in as its owner, so only the region's Admins can open it. "
            "Give it an owner to change that."
        )
    if visibility == "members" and not others and (not owner or owned_by_token):
        out.append(
            "It has no members and nobody signs in as its owner, so only the "
            "region's Admins can open it. Add members to share it."
        )
    elif visibility == "members" and not others:
        out.append("It has no members yet, so only its owner and the region's Admins can open it.")
    if owned_by_token and visibility == "everyone":
        out.append(
            "It was made with the region's API token, so no person owns it. "
            "Give it an owner so someone can manage it without being an Admin."
        )
    return out


def _entry(context: ServiceContext, kb: dict[str, Any], configured: bool) -> dict[str, Any]:
    if configured:
        return {
            "id": kb["id"],
            "name": kb["name"],
            "kind": "configured",
            "lifecycle": "active",
            "visibility": "everyone",
            "who_can_open": "Everyone with access to this region",
            "owner": None,
            "members": [],
            "can_change": False,
            "change_with": "region access (Admin → Access, grant_access)",
            "warnings": [],
        }
    row = kb_scope.lifecycle_row(context.state, kb["id"]) or {}
    visibility = str(row.get("visibility") or kb.get("visibility") or "everyone")
    owner = row.get("owner")
    # The owner is its own field; members are everyone else let in.
    members = [
        member
        for member in kb_members.list_members(context, kb["id"])["members"]
        if not member.get("owner")
    ]
    return {
        "id": kb["id"],
        "name": kb["name"],
        "kind": "pooled",
        "lifecycle": kb.get("lifecycle"),
        "visibility": visibility,
        "who_can_open": VISIBILITY_WORDS.get(visibility, visibility),
        "owner": owner,
        "members": [
            {key: member.get(key) for key in ("member", "display_name", "kind")}
            for member in members
        ],
        "can_change": _can_change(row),
        "change_with": None,
        "warnings": _warnings(visibility, owner, members),
    }


def _people(context: ServiceContext, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each person the region knows, and the knowledge bases they can open.

    A person is anyone granted a region role, and anyone named as an owner or
    a member. A group member (``group:<name>``) is listed as the group, since
    who is in it is the identity provider's answer at sign-in time.
    """

    configured = context.config.knowledge_base_id
    roles: dict[str, str] = {}
    for row in access_grants.rows(context.state, configured):
        if row["kind"] == access_grants.USER and row.get("email"):
            roles[str(row["email"]).lower()] = str(row.get("role") or "")
    names: set[str] = set(roles)
    for entry in entries:
        if entry["owner"] and str(entry["owner"]).lower() != SHARED_TOKEN_PRINCIPAL:
            names.add(str(entry["owner"]).lower())
        names.update(str(m["member"]).lower() for m in entry["members"] if m.get("member"))
    people: list[dict[str, Any]] = []
    for name in sorted(names):
        role = roles.get(name)
        admin = role == "Admin"
        opens: list[str] = []
        for entry in entries:
            if entry["kind"] == "configured":
                if role or name.startswith("group:"):
                    opens.append(entry["id"])
                continue
            owner = str(entry["owner"] or "").lower()
            member = any(str(m["member"]).lower() == name for m in entry["members"])
            if (
                admin
                or entry["visibility"] == "everyone"
                and (role or name.startswith("group:"))
                or owner == name
                or entry["visibility"] == "members"
                and member
            ):
                opens.append(entry["id"])
        people.append(
            {
                "person": name,
                "kind": "group" if name.startswith("group:") else "person",
                "region_role": role,
                "knowledge_bases": opens,
                # Named as an owner or member but holding no region role:
                # they cannot sign in to open anything until they get one.
                "needs_region_access": not role and not name.startswith("group:"),
            }
        )
    return people


def access_map(context: ServiceContext) -> dict[str, Any]:
    """Every knowledge base the caller can see, who can open it, and (for an
    Admin) which knowledge bases each person can open."""

    from pheasant.services import knowledge_bases

    configured = context.config.knowledge_base_id
    entries = [
        _entry(context, kb, kb["id"] == configured)
        for kb in knowledge_bases.list_all(context)
        if kb.get("lifecycle") != "purge_scheduled"
    ]
    admin = allowed("security.manage")
    return {
        "knowledge_bases": entries,
        "people": _people(context, entries) if admin else None,
        "visibilities": [
            {"value": value, "who_can_open": words} for value, words in VISIBILITY_WORDS.items()
        ],
        "warnings": sum(len(entry["warnings"]) for entry in entries),
    }


def access_of(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    """One knowledge base's entry of :func:`access_map`."""

    from pheasant.services.errors import UnknownKnowledgeBase

    for entry in access_map(context)["knowledge_bases"]:
        if entry["id"] == kb_id:
            return entry
    raise UnknownKnowledgeBase(kb_id)


def _owner_key(owner: str) -> str:
    key = " ".join((owner or "").split())
    if not key or " " in key or len(key) > 320 or key.startswith("group:"):
        raise InvalidRequest("name an owner by sign-in name or email ('dana@example.com')")
    return key


def set_access(context: ServiceContext, kb_id: str, change: AccessChange) -> dict[str, Any]:
    """Change a pooled knowledge base's visibility, owner and members together.

    Its owner or an Admin. Every part is checked before anything is written,
    so a mistyped member leaves the knowledge base as it was. Repeating a
    change changes nothing more (members are keyed, the rest are values).
    """

    from pheasant.services import knowledge_bases

    row = knowledge_bases._require_pooled(context, kb_id)
    knowledge_bases._require_manager(row)
    if change.visibility is not None and change.visibility not in knowledge_bases.VISIBILITIES:
        raise InvalidRequest(f"visibility is one of {', '.join(knowledge_bases.VISIBILITIES)}")
    owner = _owner_key(change.owner) if change.owner is not None else None
    adding = [kb_members._member_key(member) for member in change.add_members or []]
    removing = [kb_members._member_key(member) for member in change.remove_members or []]
    if set(adding) & set(removing):
        raise InvalidRequest("a member cannot be added and removed in one change")

    values: dict[str, Any] = {}
    if change.visibility is not None and change.visibility != row.get("visibility"):
        values["visibility"] = change.visibility
    if owner is not None and owner.lower() != str(row.get("owner") or "").lower():
        values["owner"] = owner
    if values:
        knowledge_bases._set(context, kb_id, **values)
        kb_scope.invalidate()
    actor = knowledge_bases._actor() or "local"
    for key in adding:
        access_grants.upsert(
            context.state,
            kb_id=kb_id,
            kind=kb_members.MEMBER,
            tenant_id="",
            key=key,
            role=None,
            granted_by=actor,
            email=key,
            display_name=None,
        )
    removed = [
        key
        for key in removing
        if access_grants.delete(
            context.state, kb_id, access_grants.grant_id(kb_id, kb_members.MEMBER, "", key)
        )
    ]
    if adding or removed:
        audit.record(
            context.state,
            "knowledge_base.members_changed",
            "knowledge_base",
            kb_id,
            knowledge_base=kb_id,
            details={"added": adding, "removed": removed},
        )
    kb_scope.invalidate()
    for entry in access_map(context)["knowledge_bases"]:
        if entry["id"] == kb_id:
            return entry
    # The change hid it from the caller (they handed it away and are not an Admin).
    return {"id": kb_id, "hidden_from_you": True}
