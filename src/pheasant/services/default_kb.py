from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import workspace_scope
from pheasant.security.authorization import allowed, require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, audit, kb_scope
from pheasant.services.errors import InvalidRequest, UnknownKnowledgeBase


@dataclass(frozen=True)
class DefaultRequest:
    knowledge_base: str | None = None
    create: bool = False
    name: str | None = None
    visibility: str | None = None


def _principal() -> str:
    identity = current_identity()
    principal = (identity.principal or "").strip().lower() if identity is not None else ""
    if not principal:
        raise InvalidRequest("sign in to have a default knowledge base")
    return principal


def _workspace() -> str:
    return workspace_scope.workspace() or "default"


def stored(context: ServiceContext, principal: str | None = None) -> str | None:
    who = principal or _principal_or_none()
    if not who:
        return None
    rows = context.state.rows(
        "SELECT default_kb FROM person_defaults WHERE workspace_id=? AND principal=?",
        (_workspace(), who),
    )
    return str(rows[0]["default_kb"]) if rows else None


def _principal_or_none() -> str | None:
    identity = current_identity()
    principal = (identity.principal or "").strip().lower() if identity is not None else ""
    return principal or None


def _usable(context: ServiceContext, kb_id: str) -> bool:
    if kb_id == context.config.knowledge_base_id:
        return True
    row = kb_scope.lifecycle_row(context.state, kb_id)
    return (
        row is not None
        and not kb_scope.is_storage(row)
        and row.get("status") != "purged"
        and kb_scope.visible(row, context.state, context.config)
    )


def for_writes(context: ServiceContext) -> str | None:
    kb_id = stored(context)
    if kb_id and _usable(context, kb_id):
        return kb_id
    return None


def describe(context: ServiceContext) -> dict[str, Any]:
    require_permission("knowledge.use")
    principal = _principal()
    kb_id = stored(context, principal)
    usable = bool(kb_id) and _usable(context, kb_id or "")
    row = kb_scope.lifecycle_row(context.state, kb_id) if usable and kb_id else None
    return {
        "principal": principal,
        "knowledge_base": kb_id if usable else None,
        "set": usable,
        "visibility": (row or {}).get("visibility") or ("everyone" if usable else None),
        "owner": (row or {}).get("owner"),
        "falls_back_to": None if usable else context.config.knowledge_base_id,
    }


def set_default(context: ServiceContext, request: DefaultRequest) -> dict[str, Any]:
    require_permission("knowledge.use")
    principal = _principal()
    if request.create:
        from pheasant.services import knowledge_bases

        if not request.name:
            raise InvalidRequest("name the knowledge base to create")
        visibility = request.visibility or "private"
        knowledge_bases.check_visibility(visibility)
        if not allowed("sources.manage"):
            from pheasant.security.authorization import PermissionDenied

            raise PermissionDenied("sources.manage")
        made = knowledge_bases.create(
            context,
            knowledge_bases.CreateRequest(name=request.name, visibility=visibility),
        )
        kb_id = str(made.get("id") or knowledge_bases.slug(request.name))
    else:
        if not request.knowledge_base:
            raise InvalidRequest("name a knowledge base, or create one")
        kb_id = context.knowledge_base(request.knowledge_base)
        if not _usable(context, kb_id):
            raise UnknownKnowledgeBase(kb_id)
    now = datetime.now(UTC).isoformat(timespec="seconds")
    context.state.execute(
        "INSERT INTO person_defaults(workspace_id, principal, default_kb, updated_at) "
        "VALUES(?,?,?,?) ON CONFLICT(workspace_id, principal) DO UPDATE SET "
        "default_kb=excluded.default_kb, updated_at=excluded.updated_at",
        (_workspace(), principal, kb_id, now),
    )
    audit.record(
        context.state,
        "person.default_knowledge_base",
        "person",
        principal,
        knowledge_base=kb_id,
        details={"knowledge_base": kb_id, "created": bool(request.create)},
    )
    return describe(context)
