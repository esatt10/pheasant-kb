from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import change_events, private_scope
from pheasant.security.authorization import allowed, require_permission
from pheasant.security.identity import SHARED_TOKEN_PRINCIPAL, current_identity
from pheasant.services import ServiceContext, audit, kb_scope
from pheasant.services.errors import (
    InvalidRequest,
    NotPermitted,
    PrivateNeedsRowSecurity,
    SourceNotFound,
    UnknownKnowledgeBase,
)

TARGETS = ("knowledge_base", "folder", "document")
FROZEN = "owner_disabled"


@dataclass(frozen=True)
class VisibilityRequest:
    target: str
    visibility: str | None = None
    knowledge_base: str | None = None
    source: str | None = None
    path: str | None = None
    private: bool | None = None


def _principal() -> str:
    identity = current_identity()
    principal = (identity.principal or "").strip().lower() if identity is not None else ""
    if not principal or principal == SHARED_TOKEN_PRINCIPAL:
        raise InvalidRequest("sign in as a person to own private content")
    return principal


def require_owner_for_private(row: dict[str, Any], owner: str | None) -> None:
    named = str(owner or row.get("owner") or "").strip().lower()
    if not named or named == SHARED_TOKEN_PRINCIPAL:
        raise InvalidRequest("a private knowledge base needs a person as its owner")


def after_kb_change(context: ServiceContext, kb_id: str, old: str, new: str) -> None:
    if "private" not in {old, new}:
        return
    private_scope.invalidate()
    kb_scope.invalidate()
    sources = kb_scope.sources_of(context.state, kb_id, context.config.knowledge_base_id)
    private_scope.restamp(context.state, source_ids=list(sources))
    if old == "private" and new != "private":
        _thaw(context, kb_id)
    if new == "private":
        from pheasant.services import a2a_publish

        a2a_publish.withdraw(context, kb_id, "made private")
    audit.record(
        context.state,
        "knowledge_base.visibility_changed",
        "knowledge_base",
        kb_id,
        knowledge_base=kb_id,
        details={"from": old, "to": new},
    )


def set_visibility(context: ServiceContext, request: VisibilityRequest) -> dict[str, Any]:
    if request.target not in TARGETS:
        raise InvalidRequest(f"target is one of {', '.join(TARGETS)}")
    if request.target == "knowledge_base":
        from pheasant.services import kb_access

        if not request.visibility:
            raise InvalidRequest("name a visibility: private, owner, members or everyone")
        kb_id = context.knowledge_base(request.knowledge_base)
        return kb_access.set_access(
            context, kb_id, kb_access.AccessChange(visibility=request.visibility)
        )
    return mark_path(context, request)


def _source_row(context: ServiceContext, name: str) -> dict[str, Any]:
    row = context.state.get_source(name)
    if not row or context.state.source_removed(name):
        raise SourceNotFound(name)
    return dict(row)


def mark_path(context: ServiceContext, request: VisibilityRequest) -> dict[str, Any]:
    if not private_scope.enforced():
        raise PrivateNeedsRowSecurity()
    require_permission("knowledge.use")
    principal = _principal()
    if not request.source:
        raise InvalidRequest("name the source holding the folder or document")
    private = (
        bool(request.private) if request.private is not None else (request.visibility == "private")
    )
    kb_id = context.knowledge_base(request.knowledge_base)
    configured = context.config.knowledge_base_id
    source = kb_scope.qualify(kb_id, request.source, configured)
    _source_row(context, source)
    prefix = str(request.path or "").strip().lstrip("/")
    if request.target == "folder" and prefix and not prefix.endswith("/"):
        prefix += "/"
    if request.target == "document" and not prefix:
        raise InvalidRequest("name the document's path")
    existing = next(
        (
            m
            for m in private_scope.marks(context.state, kb_id)
            if m["source_id"] == source and m["path_prefix"] == prefix
        ),
        None,
    )
    if private:
        if not allowed("sources.manage") and not _owns_kb(context, kb_id, principal):
            raise NotPermitted("only the knowledge base's owner or a Contributor marks it private")
        private_scope.mark(
            context.state, kb_id=kb_id, source_id=source, path_prefix=prefix, owner=principal
        )
    else:
        if existing is None:
            return _answer(kb_id, source, prefix, False)
        if str(existing["owner_principal"]).lower() != principal:
            raise NotPermitted("only its owner makes private content shared")
        private_scope.unmark(context.state, source_id=source, path_prefix=prefix)
    private_scope.restamp(context.state, source_ids=[source])
    audit.record(
        context.state,
        "document.visibility_changed",
        request.target,
        f"{source}/{prefix}",
        knowledge_base=kb_id,
        details={"private": private, "source": source, "path": prefix},
    )
    return _answer(kb_id, source, prefix, private)


def _answer(kb_id: str, source: str, prefix: str, private: bool) -> dict[str, Any]:
    return {
        "knowledge_base": kb_id,
        "source": source,
        "path": prefix,
        "private": private,
        "visibility": "private" if private else "shared",
    }


def _owns_kb(context: ServiceContext, kb_id: str, principal: str) -> bool:
    row = kb_scope.lifecycle_row(context.state, kb_id) or {}
    return str(row.get("owner") or "").lower() == principal


def owns_private_kb(context: ServiceContext, kb_id: str) -> bool:
    identity = current_identity()
    principal = (identity.principal or "").lower() if identity is not None else ""
    if not principal or principal == SHARED_TOKEN_PRINCIPAL:
        return False
    row = kb_scope.lifecycle_row(context.state, kb_id) or {}
    return row.get("visibility") == "private" and str(row.get("owner") or "").lower() == principal


def require_open(context: ServiceContext, kb_id: str) -> None:
    from pheasant.security import workers

    row = kb_scope.lifecycle_row(context.state, kb_id) or {}
    if row.get("visibility") != "private" or owns_private_kb(context, kb_id):
        return
    if current_identity() is not None or not workers.unattended():
        raise UnknownKnowledgeBase(kb_id)


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def private_kbs_of(context: ServiceContext, person: str) -> list[dict[str, Any]]:
    return context.state.rows(
        "SELECT kb_id, status, purge_after FROM knowledge_base_lifecycle "
        "WHERE visibility='private' AND lower(owner)=?",
        (person.strip().lower(),),
    )


def freeze_owner(context: ServiceContext, person: str) -> list[str]:
    from pheasant.services import knowledge_bases

    days = int(getattr(context.config.knowledge_bases, "private_retention_days", 30) or 30)
    frozen: list[str] = []
    for row in private_kbs_of(context, person):
        kb_id = str(row["kb_id"])
        if row["status"] in {"purged", "purge_scheduled"}:
            continue
        knowledge_bases._set(
            context,
            kb_id,
            status="purge_scheduled",
            archived_at=_iso(_now()),
            purge_after=_iso(_now() + timedelta(days=days)),
            template=FROZEN,
        )
        knowledge_bases._pause_sources(context, kb_id, paused=True)
        audit.record(
            context.state,
            "knowledge_base.frozen",
            "knowledge_base",
            kb_id,
            knowledge_base=kb_id,
            details={"owner": person, "purge_after_days": days},
        )
        frozen.append(kb_id)
    kb_scope.invalidate()
    return frozen


def _thaw(context: ServiceContext, kb_id: str) -> None:
    from pheasant.services import knowledge_bases

    row = kb_scope.lifecycle_row(context.state, kb_id) or {}
    if row.get("template") != FROZEN or row.get("status") != "purge_scheduled":
        return
    knowledge_bases._set(
        context, kb_id, status="active", archived_at=None, purge_after=None, template="empty"
    )
    knowledge_bases._pause_sources(context, kb_id, paused=False)


def notify_owner(context: ServiceContext, kb_id: str, action: str) -> None:
    row = kb_scope.lifecycle_row(context.state, kb_id) or {}
    owner = str(row.get("owner") or "")
    if row.get("visibility") != "private" or not owner:
        return
    identity = current_identity()
    actor = (identity.principal or "").lower() if identity is not None else ""
    if actor == owner.lower():
        return
    audit.record(
        context.state,
        f"knowledge_base.admin_{action}",
        "knowledge_base",
        kb_id,
        knowledge_base=kb_id,
        details={"owner": owner, "action": action},
    )
    notice = (
        f"kb-{action}-{kb_id}-{_iso(_now())}",
        kb_id,
        owner.lower(),
        f"knowledge_base:{kb_id}",
        kb_id,
        f"knowledge_base_{action}",
        actor or None,
        1 if action == "suspended" else 0,
        _iso(_now()),
    )
    with context.state.conn:
        made = context.state.rows(
            "INSERT INTO watch_notices(id, kb_id, principal, artifact_id, title, reason, actor, "
            "restorable, created_at) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING "
            "RETURNING id",
            notice,
        )
        change_events.noticed(context.state, [notice] if made else [])
