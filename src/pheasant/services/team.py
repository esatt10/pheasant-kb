"""Source owners and sharing state: the source half of Team ready.

``describe_source`` carries :func:`source_block` -- who answers for the source
and, for Drive and SharePoint, when its sharing was last read and how it is
shared. :func:`set_owner` hands a source to another person;
:func:`permission_refresh` checks that a source reads sharing before the
transport starts the incremental sync that refreshes it (a sync's start is the
transport's, as `sync_source` is on both surfaces).

Ownership grants nothing. Whoever owns a source still acts by their role; the
owner is who gaps, stale sharing and lapsed verifications are routed to.
"""

from __future__ import annotations

from typing import Any

from pheasant.registry import source_owners
from pheasant.security.authorization import PermissionDenied, allowed, require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, audit, kb_scope, stewardship
from pheasant.services.errors import InvalidRequest, SourceNotFound
from pheasant.sync import permissions


def source_block(context: ServiceContext, name: str, source_type: str) -> dict[str, Any]:
    """``owner`` and, for a source that reads sharing, ``permissions``."""

    owner = source_owners.get(context.state, name)
    block: dict[str, Any] = {"owner": owner["owner"] if owner else None}
    found = permissions.describe(context.state, context.config, name, source_type)
    if found is not None:
        block["permissions"] = found
    # Who added its documents, where they came from, and its stewards.
    block["stewardship"] = stewardship.source_summary(context, name)
    return block


def _source(context: ServiceContext, name: str, knowledge_base: str | None) -> dict[str, Any]:
    row = context.state.get_source(name) if name else None
    if not row or str(row.get("name") or "").startswith("__"):
        raise SourceNotFound(name)
    kb_scope.require_source(context, context.knowledge_base(knowledge_base), str(row["name"]))
    return row


def set_owner(
    context: ServiceContext, name: str, owner: str | None, knowledge_base: str | None = None
) -> dict[str, Any]:
    """Give a source to ``owner`` (an email or sign-in name), or clear it with None.

    The current owner hands it on; an Admin may set any source's owner.
    """

    require_permission("sources.manage")
    row = _source(context, name, knowledge_base)
    source_name = str(row["name"])
    current = source_owners.get(context.state, source_name)
    identity = current_identity()
    actor = identity.principal if identity is not None and identity.principal else None
    if (
        current
        and actor
        and str(current["owner"]).lower() != actor.lower()
        and not allowed("security.manage")
    ):
        raise PermissionDenied("security.manage")
    wanted = (owner or "").strip().lower() or None
    if wanted is not None and (len(wanted) > 320 or any(ch.isspace() for ch in wanted)):
        raise InvalidRequest("name an owner by sign-in name or email, e.g. 'dana@example.com'")
    source_owners.assign(context.state, source_name, wanted, actor or "local")
    audit.record(
        context.state,
        "source.owner_set",
        "source",
        source_name,
        knowledge_base=context.knowledge_base(knowledge_base),
        details={"owner": wanted, "previous": current["owner"] if current else None},
    )
    return {"source": source_name, "owner": wanted}


def permission_refresh(
    context: ServiceContext, name: str, knowledge_base: str | None = None
) -> dict[str, Any]:
    """Refuse a source that reads no sharing; record the request otherwise.

    Returns the source's registered name, which the transport syncs
    (incrementally: unchanged files are not read, only their sharing).
    """

    require_permission("sources.manage")
    row = _source(context, name, knowledge_base)
    source_type = str(row.get("type") or "")
    if source_type not in permissions.SHARING_CONNECTORS:
        raise InvalidRequest(
            f"source {row['name']!r} ({source_type or 'unknown type'}) carries no sharing to "
            "refresh; only Google Drive and SharePoint sources do"
        )
    audit.record(
        context.state,
        "source.permissions_refresh",
        "source",
        str(row["name"]),
        knowledge_base=context.knowledge_base(knowledge_base),
    )
    return {"source": str(row["name"]), "mode": "incremental"}
