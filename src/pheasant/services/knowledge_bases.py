from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.registry.kb_names import KB_ID, SEP, invalidate, local_name, qualify
from pheasant.security.authorization import allowed, require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext
from pheasant.services.errors import (
    ConfiguredKnowledgeBase,
    InvalidRequest,
    KnowledgeBaseArchived,
    KnowledgeBaseExists,
    KnowledgeBaseLimit,
    KnowledgeBasesDisabled,
    RemovalConfirmationRequired,
    UnknownKnowledgeBase,
)
from pheasant.services.kb_dependencies import _impact

logger = logging.getLogger(__name__)

KINDS = ("long", "short")
VISIBILITIES = ("everyone", "owner", "members", "private")
TEMPLATES = ("empty", "copy")


@dataclass(frozen=True)
class CreateRequest:
    name: str
    description: str | None = None
    ttl_days: int | None = None
    visibility: str = "everyone"
    template: str = "empty"
    copy_from: str | None = None
    sources: list[str] = field(default_factory=list)
    actor: str = "ui"
    transport: str = "http"
    workspace: str | None = None
    opening: bool = False


@dataclass(frozen=True)
class UpdateRequest:
    description: str | None = None
    ttl_days: int | None = None
    visibility: str | None = None
    pinned: bool | None = None


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat().replace("+00:00", "Z") if moment else None


def _parse(text: str | None) -> datetime | None:
    if not text:
        return None
    return datetime.fromisoformat(str(text).replace("Z", "+00:00"))


def slug(name: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return text[:48].strip("-")


def _settings(context: ServiceContext) -> Any:
    return context.config.knowledge_bases


def _actor() -> str | None:
    identity = current_identity()
    return identity.principal if identity is not None and identity.principal else None


def _row(context: ServiceContext, kb_id: str) -> dict[str, Any] | None:
    rows = context.state.rows(
        "SELECT l.*, kb.name AS display_name, kb.description FROM knowledge_base_lifecycle l "
        "JOIN knowledge_bases kb ON kb.id=l.kb_id WHERE l.kb_id=?",
        (kb_id,),
    )
    return dict(rows[0]) if rows else None


def _require_pooled(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    from pheasant.services import kb_scope

    if kb_id in (context.config.knowledge_base_id, context.config.knowledge_base_alias):
        raise ConfiguredKnowledgeBase(kb_id)
    row = _row(context, kb_id)
    if (
        row is None
        or kb_scope.is_storage(row)
        or row["status"] in ("purged", "opening")
        or not kb_scope.visible(row, context.state, context.config)
    ):
        raise UnknownKnowledgeBase(kb_id)
    return row


def check_visibility(visibility: str) -> None:
    if visibility not in VISIBILITIES:
        raise InvalidRequest(f"visibility is one of {', '.join(VISIBILITIES)}")
    if visibility == "private":
        from pheasant.persistence import private_scope
        from pheasant.services.errors import PrivateNeedsRowSecurity

        if not private_scope.enforced():
            raise PrivateNeedsRowSecurity()


def _require_manager(row: dict[str, Any]) -> None:
    require_permission("sources.manage")
    actor = _actor()
    owner = str(row.get("owner") or "")
    if owner and actor and actor.lower() != owner.lower() and not allowed("security.manage"):
        from pheasant.security.authorization import PermissionDenied

        raise PermissionDenied("security.manage")


def require_writable(context: ServiceContext, kb_id: str, source: str | None = None) -> None:
    if kb_id == context.config.knowledge_base_id:
        return
    from pheasant.services import kb_scope

    row = kb_scope.lifecycle_row(context.state, kb_id)
    if row is not None and row["status"] != "active":
        raise KnowledgeBaseArchived(kb_id, str(row["status"]))
    from pheasant.services import pack_follow

    pack_follow.require_editable(context, kb_id, source)


def _set(context: ServiceContext, kb_id: str, **values: Any) -> None:
    values["updated_at"] = _iso(_now())
    values["updated_by"] = _actor()
    assignments = ", ".join(f"{column}=?" for column in values)
    context.state.execute(
        f"UPDATE knowledge_base_lifecycle SET {assignments} WHERE kb_id=?",
        (*values.values(), kb_id),
    )
    invalidate()
    from pheasant.services import audit

    changed = {k: v for k, v in values.items() if k not in {"updated_at", "updated_by"}}
    audit.record(
        context.state,
        "knowledge_base.changed",
        "knowledge_base",
        kb_id,
        knowledge_base=kb_id,
        details=changed,
    )


def _expiry(context: ServiceContext, ttl_days: int | None, start: datetime) -> str | None:
    days = _settings(context).default_ttl_days if ttl_days is None else ttl_days
    if days is None or int(days) <= 0:
        return None
    if int(days) > 3650:
        raise InvalidRequest("ttl_days is at most 3650")
    return _iso(start + timedelta(days=int(days)))


def _workspace_for(context: ServiceContext, requested: str | None) -> str:
    from pheasant.persistence import workspace_scope
    from pheasant.services import workspaces

    scope = workspace_scope.current()
    wanted = (requested or "").strip()
    if scope == workspace_scope.NONE:
        raise workspaces.UnknownWorkspace("This request has no workspace.")
    if scope != workspace_scope.ALL:
        if wanted and wanted != scope:
            raise workspaces.UnknownWorkspace(f"Unknown workspace: {wanted}")
        return scope
    if not wanted:
        return workspaces.default_workspace(context)
    if not any(r["workspace_id"] == wanted for r in workspaces.directory(context, fresh=True)):
        raise workspaces.UnknownWorkspace(f"Unknown workspace: {wanted}")
    return wanted


def create(context: ServiceContext, request: CreateRequest) -> dict[str, Any]:
    require_permission("sources.manage")
    settings = _settings(context)
    if not settings.enabled:
        raise KnowledgeBasesDisabled()
    kb_id = slug(request.name)
    if not KB_ID.match(kb_id):
        raise InvalidRequest(
            "name a knowledge base with 3 to 48 letters, digits or hyphens, e.g. 'q3-launch'"
        )
    if SEP in request.name:
        raise InvalidRequest(f"a knowledge base name cannot contain {SEP!r}")
    check_visibility(request.visibility)
    if request.visibility == "private":
        from pheasant.services import private_visibility

        private_visibility.require_owner_for_private({}, _actor())
    if request.template not in TEMPLATES:
        raise InvalidRequest(f"template is one of {', '.join(TEMPLATES)}")
    configured = (context.config.knowledge_base_id, context.config.knowledge_base_alias)
    if kb_id in configured or context.state.rows(
        "SELECT 1 FROM knowledge_bases WHERE id=? UNION ALL SELECT 1 FROM fluid_heads WHERE id=?",
        (kb_id, kb_id),
    ):
        raise KnowledgeBaseExists(kb_id)
    held = context.state.rows(
        "SELECT COUNT(*) AS n FROM knowledge_base_lifecycle "
        "WHERE status<>'purged' AND kind<>'composed'"
    )
    if held and int(held[0]["n"]) >= int(settings.max_pooled):
        raise KnowledgeBaseLimit(int(settings.max_pooled))
    copied: list[dict[str, Any]] = []
    if request.template == "copy":
        if not request.copy_from:
            raise InvalidRequest("template 'copy' needs copy_from: the knowledge base to copy")
        source_kb = context.knowledge_base(request.copy_from)
        copied = [
            row
            for row in context.state.rows(
                "SELECT name, config_json FROM sources WHERE knowledge_base_id=? ORDER BY name",
                (source_kb,),
            )
            if not context.state.source_removed(str(row["name"]))
            and not str(row["name"]).startswith("__")
        ]
    workspace = _workspace_for(context, request.workspace)
    now = _now()
    expires = _expiry(context, request.ttl_days, now)
    owner = _actor()
    context.state.execute(
        "INSERT INTO knowledge_bases(id,name,description,config_hash,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
        (kb_id, request.name.strip(), request.description, "pooled", _iso(now), _iso(now)),
    )
    context.state.execute(
        "INSERT INTO knowledge_base_lifecycle(kb_id,kind,status,visibility,owner,template,"
        "copied_from,expires_at,archived_at,purge_after,pinned,created_at,updated_at,updated_by,"
        "workspace_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(kb_id) DO NOTHING",
        (
            kb_id,
            "short" if expires else "long",
            "opening" if request.opening else "active",
            request.visibility,
            owner,
            request.template,
            request.copy_from if request.template == "copy" else None,
            expires,
            None,
            None,
            0,
            _iso(now),
            _iso(now),
            owner,
            workspace,
        ),
    )
    invalidate()
    if (_row(context, kb_id) or {}).get("created_at") != _iso(now):
        raise KnowledgeBaseExists(kb_id)
    added = _copy_sources(context, kb_id, copied)
    for target in request.sources:
        from pheasant.services import quick_add

        result = quick_add.add_targets(
            context,
            quick_add.AddTargetRequest(
                target=target,
                knowledge_base=kb_id,
                actor=request.actor,
                transport=request.transport,
            ),
        )
        added.extend(str(source.get("name")) for source in result.get("sources", []))
    from pheasant.services import audit

    audit.record(
        context.state,
        "knowledge_base.created",
        "knowledge_base",
        kb_id,
        knowledge_base=kb_id,
        details={"visibility": request.visibility},
    )
    if request.opening:
        return {"id": kb_id, "name": request.name.strip(), "lifecycle": "opening"}
    described = describe(context, kb_id)
    described["sources_added"] = added
    return described


def _copy_sources(context: ServiceContext, kb_id: str, rows: list[dict[str, Any]]) -> list[str]:
    import json

    from pheasant.config.schema import PheasantConfig
    from pheasant.registry.source_registry import SourceRegistry

    registry = SourceRegistry(context.config, context.state)
    names: list[str] = []
    for row in rows:
        payload = json.loads(row["config_json"])
        payload["name"] = qualify(
            kb_id, local_name(str(row["name"])), context.config.knowledge_base_id
        )
        source = PheasantConfig.model_validate({"sources": [payload]}).sources[0]
        registry.register_source(source)
        context.config.sources = [s for s in context.config.sources if s.name != source.name]
        context.config.sources.append(source)
        names.append(source.name)
    return names


def _kb_key(context: ServiceContext) -> Any:
    configured = context.config.knowledge_base_id
    pooled = {
        str(r["kb_id"]) for r in context.state.rows("SELECT kb_id FROM knowledge_base_lifecycle")
    }

    def key(kb: Any) -> str:
        return str(kb) if str(kb) in pooled else configured

    return key


def _counts(context: ServiceContext) -> dict[str, dict[str, Any]]:
    from pheasant.persistence import workspace_scope

    with workspace_scope.system():
        return _aggregate_counts(context)


def _aggregate_counts(context: ServiceContext) -> dict[str, dict[str, Any]]:
    key = _kb_key(context)
    out: dict[str, dict[str, Any]] = {}

    def slot(kb: Any) -> dict[str, Any]:
        return out.setdefault(
            key(kb),
            {
                "source_count": 0,
                "last_indexed_at": None,
                "status": "registered",
                "documents": 0,
                "bytes": 0,
            },
        )

    for row in context.state.rows(
        "SELECT s.knowledge_base_id AS kb, s.name, s.last_indexed_at, s.last_status FROM sources s "
        "WHERE NOT EXISTS (SELECT 1 FROM removed_sources r WHERE r.source_id=s.id)"
    ):
        if str(row["name"]).startswith("__"):
            continue
        entry = slot(row["kb"])
        entry["source_count"] += 1
        last = row["last_indexed_at"]
        if last and (entry["last_indexed_at"] is None or str(last) > str(entry["last_indexed_at"])):
            entry["last_indexed_at"] = last
            entry["status"] = row["last_status"] or entry["status"]
    for row in context.state.rows(
        "SELECT s.knowledge_base_id AS kb, COUNT(a.id) AS documents, "
        "COALESCE(SUM(a.size_bytes),0) AS bytes FROM artifacts a "
        "JOIN sources s ON s.id=a.source_id "
        "GROUP BY s.knowledge_base_id"
    ):
        entry = slot(row["kb"])
        entry["documents"] += int(row["documents"])
        entry["bytes"] += int(row["bytes"])
    return out


def _shape(row: dict[str, Any], counts: dict[str, Any], configured: bool) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row.get("name") or row["id"],
        "description": row.get("description"),
        "updated_at": row.get("updated_at"),
        "source_count": counts.get("source_count", 0),
        "status": counts.get("status", "registered"),
        "last_indexed_at": counts.get("last_indexed_at"),
        "documents": counts.get("documents", 0),
        "bytes": counts.get("bytes", 0),
        "kind": "configured" if configured else row.get("kind", "long"),
        "lifecycle": "active" if configured else row.get("lifecycle", "active"),
        "visibility": "everyone" if configured else row.get("visibility", "everyone"),
        "owner": None if configured else row.get("owner"),
        "expires_at": None if configured else row.get("expires_at"),
        "purge_after": None if configured else row.get("purge_after"),
        "pinned": False if configured else bool(row.get("pinned")),
        "created_at": row.get("created_at"),
        "copied_from": None if configured else row.get("copied_from"),
    }


def list_for_mcp(
    context: ServiceContext,
    *,
    overview_mode: bool = False,
    access: bool = False,
    composition_v1: bool = False,
) -> dict[str, Any]:
    from pheasant.services import kb_access

    result = (
        overview(context)
        if overview_mode
        else {"knowledge_bases": list_all(context, composition_v1=composition_v1)}
    )
    if access:
        result["access"] = kb_access.access_map(context)
    return result


def list_all(
    context: ServiceContext, *, include_archived: bool = True, composition_v1: bool = False
) -> list[dict[str, Any]]:
    from pheasant.services import kb_scope, pack_versions

    configured = context.config.knowledge_base_id
    packed = pack_versions.badges(context)
    counts = _counts(context)
    rows = context.state.rows(
        "SELECT kb.id, kb.name, kb.description, kb.created_at, kb.updated_at, l.kind, "
        "l.status AS lifecycle, l.visibility, l.owner, l.expires_at, l.purge_after, l.pinned, "
        "l.copied_from FROM knowledge_bases kb LEFT JOIN knowledge_base_lifecycle l "
        "ON l.kb_id=kb.id ORDER BY kb.name"
    )
    listed: list[dict[str, Any]] = []
    for raw in rows:
        row = dict(raw)
        is_configured = row["id"] == configured
        if is_configured:
            row["name"] = context.config.knowledge_base_name
        if not is_configured:
            if row.get("lifecycle") in (None, "purged", "opening") or kb_scope.is_storage(row):
                continue
            if not kb_scope.visible(row, context.state, context.config):
                continue
            if not include_archived and row["lifecycle"] != "active":
                continue
        shaped = _shape(row, counts.get(row["id"], {}), is_configured)
        if row["id"] in packed:
            shaped["pack"] = packed[row["id"]]
        listed.append(shaped)
    if not any(entry["id"] == configured for entry in listed):
        listed.append(
            _shape(
                {"id": configured, "name": context.config.knowledge_base_name},
                counts.get(configured, {}),
                True,
            )
        )
    if composition_v1:
        from pheasant.services import fluid_cut

        for entry in listed:
            entry.setdefault("composition_mode", "owned")
            entry.setdefault("lifetime_mode", "managed")
        listed.extend(fluid_cut.list_virtual(context))
    listed.sort(
        key=lambda entry: (
            entry["kind"] != "configured",
            entry["kind"] in {"composed", "task"},
            entry["name"].lower(),
        )
    )
    return listed


def describe(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    from pheasant.services import fluid_cut

    cut = fluid_cut.cut_for(context, kb_id)
    if cut is not None:
        from pheasant.services import portability

        return {
            **fluid_cut._entry(cut, cut.kb_id),
            "sources": sorted(cut.allowed_sources),
            "portability": portability.describe_cut(context, cut),
        }
    kb_id = context.knowledge_base(kb_id)
    for entry in list_all(context):
        if entry["id"] == kb_id:
            from pheasant.services import kb_scope, portability

            entry["portability"] = portability.describe(context, kb_id)
            entry["sources"] = (
                kb_scope.sources_of(context.state, kb_id, context.config.knowledge_base_id)
                if kb_id != context.config.knowledge_base_id
                else None
            )
            return entry
    raise UnknownKnowledgeBase(kb_id)


def update(context: ServiceContext, kb_id: str, request: UpdateRequest) -> dict[str, Any]:
    row = _require_pooled(context, kb_id)
    _require_manager(row)
    values: dict[str, Any] = {}
    if request.ttl_days is not None:
        expires = _expiry(context, int(request.ttl_days), _now())
        values.update(expires_at=expires, kind="short" if expires else "long")
    if request.visibility is not None:
        check_visibility(request.visibility)
        if request.visibility == "private":
            from pheasant.services import private_visibility

            private_visibility.require_owner_for_private(row, None)
        values["visibility"] = request.visibility
    if request.pinned is not None:
        values["pinned"] = 1 if request.pinned else 0
        if request.pinned:
            values.update(expires_at=None, kind="long")
    if values:
        _set(context, kb_id, **values)
        if "visibility" in values and values["visibility"] != row.get("visibility"):
            from pheasant.services import private_visibility

            private_visibility.after_kb_change(
                context, kb_id, str(row.get("visibility") or ""), values["visibility"]
            )
    if request.description is not None:
        context.state.execute(
            "UPDATE knowledge_bases SET description=?, updated_at=? WHERE id=?",
            (request.description, _iso(_now()), kb_id),
        )
    return describe(context, kb_id)


def archive(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    row = _require_pooled(context, kb_id)
    _require_manager(row)
    if row["status"] == "active":
        _set(context, kb_id, status="archived", archived_at=_iso(_now()))
        _pause_sources(context, kb_id, paused=True)
        _tell_private_owner(context, kb_id, "suspended")
    return describe(context, kb_id)


def _tell_private_owner(context: ServiceContext, kb_id: str, action: str) -> None:
    from pheasant.services import private_visibility

    private_visibility.notify_owner(context, kb_id, action)


def restore(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    row = _require_pooled(context, kb_id)
    _require_manager(row)
    if row["status"] in {"archived", "purge_scheduled"}:
        expires = _parse(row.get("expires_at"))
        values: dict[str, Any] = {"status": "active", "archived_at": None, "purge_after": None}
        if expires is not None and expires <= _now():
            values["expires_at"] = None
            values["kind"] = "long"
        _set(context, kb_id, **values)
        _pause_sources(context, kb_id, paused=False)
    return describe(context, kb_id)


def removal_impact(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    from pheasant.persistence import fluid as storage
    from pheasant.services.fluid import builder_context, shared_builder_identity

    row = _require_pooled(context, kb_id)
    _require_manager(row)
    shared_owner = builder_context(context)[1] if shared_builder_identity() else None
    storage.initialize(context.state)
    with context.state.backend.conn as conn:
        storage.lock(conn)
        return _impact(conn, kb_id, shared_owner)


def _mark_for_removal(context, kb_id, acknowledged, when, archived_at):
    from pheasant.persistence import fluid as storage
    from pheasant.services.kb_errors import DependentsAcknowledgementRequired

    storage.initialize(context.state)
    with context.state.backend.conn as conn:
        storage.lock(conn)
        if not acknowledged and _impact(conn, kb_id)["has_dependents"]:
            raise DependentsAcknowledgementRequired()
        _set(
            context,
            kb_id,
            status="purge_scheduled",
            purge_after=_iso(when),
            archived_at=archived_at or _iso(_now()),
        )


def schedule_purge(
    context: ServiceContext, kb_id: str, acknowledge_dependents: bool = False
) -> dict[str, Any]:
    row = _require_pooled(context, kb_id)
    _require_manager(row)
    if row["status"] != "purge_scheduled":
        when = _now() + timedelta(hours=int(_settings(context).purge_grace_hours))
        _mark_for_removal(context, kb_id, acknowledge_dependents, when, row.get("archived_at"))
        _pause_sources(context, kb_id, paused=True)
        _tell_private_owner(context, kb_id, "deleted")
    return describe(context, kb_id)


def cancel_purge(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    row = _require_pooled(context, kb_id)
    _require_manager(row)
    if row["status"] == "purge_scheduled":
        _set(context, kb_id, status="archived", purge_after=None)
    return describe(context, kb_id)


def _pause_sources(context: ServiceContext, kb_id: str, *, paused: bool) -> None:
    from pheasant.services import kb_scope

    for name in kb_scope.sources_of(context.state, kb_id, context.config.knowledge_base_id):
        context.state.set_source_enabled(name, not paused, "archived" if paused else "registered")
        for source in context.config.sources:
            if source.name == name:
                source.enabled = not paused
    invalidate()


def _purge(context: ServiceContext, kb_id: str, remove_source: Callable[[str], Any]) -> bool:
    from pheasant.services import kb_scope

    for name in kb_scope.sources_of(context.state, kb_id, context.config.knowledge_base_id):
        try:
            remove_source(name)
        except Exception:  # noqa: BLE001 - the next beat tries what is left
            logger.warning("Purging %s: removing %s failed", kb_id, name, exc_info=True)
            return False
    invalidate()
    if kb_scope.sources_of(context.state, kb_id, context.config.knowledge_base_id):
        return False
    context.state.execute("DELETE FROM artifact_receipts WHERE kb_id=?", (kb_id,))
    if kb_scope.is_storage(kb_scope.lifecycle_row(context.state, kb_id)):
        from pheasant.services import composed_storage

        composed_storage.purged(context.state, kb_id)
    from pheasant.services import pack_open

    pack_open.forget(context, kb_id)
    _set(context, kb_id, status="purged")
    return True


def remove_now(
    context: ServiceContext,
    kb_id: str,
    confirm: str | None,
    remove_source: Callable[[str], Any],
    acknowledge_dependents: bool = False,
) -> dict[str, Any]:
    row = _require_pooled(context, kb_id)
    require_permission("security.manage")
    if (confirm or "").strip() != kb_id:
        raise RemovalConfirmationRequired(kb_id)
    _mark_for_removal(context, kb_id, acknowledge_dependents, _now(), row.get("archived_at"))
    _pause_sources(context, kb_id, paused=True)
    _tell_private_owner(context, kb_id, "deleted")
    from pheasant.services import audit, kb_scope

    sources = kb_scope.sources_of(context.state, kb_id, context.config.knowledge_base_id)
    audit.record(
        context.state,
        "knowledge_base.removed_now",
        "knowledge_base",
        kb_id,
        knowledge_base=kb_id,
        details={
            "sources": list(sources),
            "skipped_grace_hours": _settings(context).purge_grace_hours,
        },
    )
    purged = _purge(context, kb_id, remove_source)
    return {
        "id": kb_id,
        "name": row.get("display_name") or kb_id,
        "lifecycle": "purged" if purged else "purge_scheduled",
        "removed_sources": list(sources),
        "finished": purged,
    }


def beat(
    context: ServiceContext,
    remove_source: Callable[[str], Any],
    now: datetime | None = None,
) -> dict[str, list[str]]:
    moment = now or _now()
    done: dict[str, list[str]] = {"archived": [], "purged": []}
    for row in context.state.rows(
        "SELECT kb_id, status, expires_at, purge_after, pinned FROM knowledge_base_lifecycle "
        "WHERE status IN ('active','purge_scheduled')"
    ):
        kb_id = str(row["kb_id"])
        if row["status"] == "active":
            expires = _parse(row["expires_at"])
            if expires is not None and expires <= moment and not row["pinned"]:
                _set(context, kb_id, status="archived", archived_at=_iso(moment))
                _pause_sources(context, kb_id, paused=True)
                done["archived"].append(kb_id)
            continue
        due = _parse(row["purge_after"])
        if due is None or due > moment:
            continue
        if _purge(context, kb_id, remove_source):
            done["purged"].append(kb_id)
    if done["archived"] or done["purged"]:
        logger.info("Knowledge base lifecycle: %s", done)
    return done


def overview(context: ServiceContext) -> dict[str, Any]:
    require_permission("security.manage")
    entries = list_all(context)
    activity = _activity(context)
    for entry in entries:
        entry["activity"] = activity.get(entry["id"], {"requests_7d": 0, "last_request_at": None})
    totals = {
        "knowledge_bases": len(entries),
        "pooled": sum(1 for e in entries if e["kind"] != "configured"),
        "short_lived": sum(1 for e in entries if e["kind"] == "short"),
        "archived": sum(1 for e in entries if e["lifecycle"] != "active"),
        "documents": sum(e["documents"] for e in entries),
        "bytes": sum(e["bytes"] for e in entries),
    }
    from pheasant.services import kb_storage

    totals["storage"] = kb_storage.attach(context, entries, _kb_key(context))
    expiring = sorted(
        (e for e in entries if e.get("expires_at") and e["lifecycle"] == "active"),
        key=lambda e: e["expires_at"],
    )[:10]
    return {
        "configured": context.config.knowledge_base_id,
        "totals": totals,
        "knowledge_bases": entries,
        "expiring_soon": [{"id": e["id"], "expires_at": e["expires_at"]} for e in expiring],
        "settings": {
            "enabled": bool(_settings(context).enabled),
            "default_ttl_days": int(_settings(context).default_ttl_days or 0),
            "purge_grace_hours": int(_settings(context).purge_grace_hours),
            "max_pooled": int(_settings(context).max_pooled),
            "pooled_limit_gb": float(getattr(_settings(context), "pooled_limit_gb", 0) or 0),
        },
    }


def _activity(context: ServiceContext) -> dict[str, dict[str, Any]]:
    import json

    since, configured = _iso(_now() - timedelta(days=7)), context.config.knowledge_base_id
    try:
        total = context.state.rows(
            "SELECT COUNT(*) AS n, MAX(started_at) AS last FROM interaction_events "
            "WHERE started_at >= ?",
            (since,),
        )
        tagged = context.state.rows(
            "SELECT attributes_json, started_at FROM interaction_events WHERE started_at >= ? "
            "AND attributes_json LIKE ?",
            (since, '%"knowledge_base"%'),
        )
    except Exception:  # noqa: BLE001 - observation off or no ledger: no figures
        return {}
    out: dict[str, dict[str, Any]] = {}
    pooled_calls = 0
    for row in tagged:
        try:
            kb = json.loads(row["attributes_json"] or "{}").get("knowledge_base")
        except ValueError:
            continue
        if not kb or kb == configured:
            continue
        pooled_calls += 1
        entry = out.setdefault(str(kb), {"requests_7d": 0, "last_request_at": None})
        entry["requests_7d"] += 1
        if entry["last_request_at"] is None or str(row["started_at"]) > str(
            entry["last_request_at"]
        ):
            entry["last_request_at"] = row["started_at"]
    if total:
        out[configured] = {
            "requests_7d": max(0, int(total[0]["n"] or 0) - pooled_calls),
            "last_request_at": total[0]["last"],
        }
    return out
