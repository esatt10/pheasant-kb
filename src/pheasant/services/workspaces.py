from __future__ import annotations

import re
import threading
import time
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import cache_key, schema_check, workspace_rls, workspace_scope
from pheasant.services.errors import (
    InvalidWorkspace,
    OperatorRequired,
    UnknownKnowledgeBase,
    UnknownWorkspace,
    WorkspaceConflict,
    WorkspaceDirectoryUnavailable,
)

CACHE_SECONDS = 5.0
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
_cache: dict[int, tuple[float, list[dict[str, Any]]]] = {}
_lock = threading.Lock()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def default_workspace(context: Any) -> str:
    return workspace_scope.REGION.default_workspace or str(context.config.knowledge_base_id)


def invalidate() -> None:
    with _lock:
        _cache.clear()


def directory(context: Any, *, fresh: bool = False) -> list[dict[str, Any]]:
    state = context.state
    now = time.monotonic()
    with _lock:
        hit = _cache.get(cache_key.of(state))
        if not fresh and hit is not None and now - hit[0] < CACHE_SECONDS:
            return hit[1]
    try:
        rows = [dict(row) for row in state.rows("SELECT * FROM workspaces ORDER BY workspace_id")]
    except Exception as exc:
        if workspace_scope.REGION.enforced:
            with _lock:
                _cache.pop(cache_key.of(state), None)
            raise WorkspaceDirectoryUnavailable() from exc
        return []
    with _lock:
        _cache[cache_key.of(state)] = (now, rows)
    return rows


def _row(context: Any, workspace_id: str) -> dict[str, Any] | None:
    return next((r for r in directory(context) if r["workspace_id"] == workspace_id), None)


def workspace_of_kb(context: Any, kb_id: str | None) -> str:
    default = default_workspace(context)
    configured = context.config.knowledge_base_id
    if not kb_id or kb_id in (configured, context.config.knowledge_base_alias):
        return default
    from pheasant.services import kb_scope

    try:
        row = kb_scope.lifecycle_row(context.state, kb_id)
    except Exception as exc:
        if workspace_scope.REGION.enforced:
            raise WorkspaceDirectoryUnavailable() from exc
        row = None
    if row is None:
        from pheasant.services import served_links

        if (link := served_links.row(context.state, kb_id)) is not None:
            return str(link["workspace_id"])
        from pheasant.services import fluid_cut

        if fluid_cut.known_virtual_kb(context.state, kb_id):
            return caller_workspace_or(context, default)
    if kb_scope.is_storage(row) and not kb_scope.names_storage(kb_id):
        return caller_workspace_or(context, default)
    return str((row or {}).get("workspace_id") or default)


def caller_workspace_or(context: Any, default: str) -> str:
    caller = caller_workspace(context)
    return default if caller in (workspace_scope.ALL, workspace_scope.NONE) else caller


def workspace_of_tenant(context: Any, tenant_id: str | None) -> dict[str, Any] | None:
    if not tenant_id:
        return None
    wanted = str(tenant_id).lower()
    return next(
        (r for r in directory(context) if str(r.get("tenant_id") or "").lower() == wanted),
        None,
    )


def is_active(context: Any, workspace_id: str) -> bool:
    if not workspace_scope.REGION.enforced:
        return True
    row = next(
        (r for r in directory(context, fresh=True) if r["workspace_id"] == workspace_id), None
    )
    return row is not None and str(row.get("status") or "active") == "active"


def is_pooled(context: Any) -> bool:
    return workspace_scope.REGION.enforced and len(directory(context)) > 1


def speaks_for_region(context: Any) -> bool:
    from pheasant.security.identity import current_identity
    from pheasant.services.usage import is_operator

    identity = current_identity()
    return identity is None or not identity.is_person or is_operator(context.config)


def is_company_caller(context: Any) -> bool:
    return not speaks_for_region(context) and is_pooled(context)


def _home_tenants(context: Any) -> set[str]:
    from pheasant.services.local_account import TENANT

    homes = context.config.security.entra.home_tenants()
    return {TENANT.lower(), *(str(tenant or "").lower() for tenant in homes)}


def _connected_workspace(context: Any, tenant: str) -> str | None:
    from pheasant.persistence import access_grants

    try:
        orgs = access_grants.snapshot(context.state, context.config.knowledge_base_id).orgs
    except Exception as exc:
        raise WorkspaceDirectoryUnavailable() from exc
    row = next((row for key, row in orgs.items() if str(key).lower() == tenant), None)
    return str(row.get("workspace_id") or "") or None if row else None


def _unbound_workspace(context: Any, tenant_id: str | None) -> str:
    default = default_workspace(context)
    if not is_pooled(context):
        return default
    tenant = str(tenant_id or "").lower()
    if tenant in _home_tenants(context):
        return default
    if tenant and _connected_workspace(context, tenant) == default:
        return default
    return workspace_scope.NONE


def caller_workspace(context: Any) -> str:
    from pheasant.security.identity import current_identity
    from pheasant.services.usage import is_operator

    identity = current_identity()
    if identity is None or not getattr(identity, "is_person", False) or is_operator(context.config):
        return workspace_scope.ALL
    row = workspace_of_tenant(context, getattr(identity, "tenant_id", None))
    if row is None:
        return _unbound_workspace(context, getattr(identity, "tenant_id", None))
    if row.get("status") != "active":
        return workspace_scope.NONE
    return str(row["workspace_id"])


def for_request(context: Any, requested_kb: str | None) -> tuple[str, str | None]:
    caller = caller_workspace(context)
    if requested_kb:
        workspace = workspace_of_kb(context, requested_kb)
        if caller not in (workspace_scope.ALL, workspace):
            raise UnknownKnowledgeBase(requested_kb)
        return workspace, None
    if caller in (workspace_scope.ALL, workspace_scope.NONE):
        return caller, None
    if caller == default_workspace(context):
        return caller, None
    row = _row(context, caller) or {}
    return caller, (str(row.get("home_kb") or "") or None)


def tenant_of(context: Any, workspace: str) -> str | None:
    if workspace in (workspace_scope.ALL, workspace_scope.NONE):
        return None
    if workspace == default_workspace(context):
        entra = getattr(context.config.security, "entra", None)
        return str(getattr(entra, "tenant_id", "") or "").lower() or None
    row = _row(context, workspace) or {}
    return str(row.get("tenant_id") or "").lower() or None


def admits_kb(row: dict[str, Any], context: Any) -> bool:
    scope = workspace_scope.current()
    if scope == workspace_scope.ALL:
        return True
    owner = str(row.get("workspace_id") or default_workspace(context))
    return scope == owner


def _require_operator(context: Any) -> None:
    from pheasant.services.usage import is_operator

    if not is_operator(context.config):
        raise OperatorRequired("manage workspaces.")


def _public(context: Any, row: dict[str, Any]) -> dict[str, Any]:
    workspace_id = str(row["workspace_id"])
    kbs = [
        str(r["kb_id"])
        for r in context.state.rows(
            "SELECT kb_id FROM knowledge_base_lifecycle WHERE workspace_id=? "
            "AND kind<>'composed' ORDER BY kb_id",
            (workspace_id,),
        )
    ]
    if row.get("is_default"):
        kbs.insert(0, str(context.config.knowledge_base_id))
    return {
        "workspace_id": workspace_id,
        "name": row.get("name") or workspace_id,
        "tenant_id": row.get("tenant_id") or None,
        "home_kb": row.get("home_kb") or None,
        "unit": row.get("unit") or None,
        "status": row.get("status") or "active",
        "default": bool(row.get("is_default")),
        "created_at": row.get("created_at"),
        "knowledge_bases": kbs,
        "partition": workspace_scope.partition_table(workspace_id),
    }


def current(context: Any) -> dict[str, Any]:
    scope = workspace_scope.current()
    if scope == workspace_scope.ALL:
        return {"workspace_id": None, "scope": "pool", "operator": True}
    if scope == workspace_scope.NONE:
        return {"workspace_id": None, "scope": "none", "operator": False}
    row = _row(context, scope) or {"workspace_id": scope}
    public = _public(context, row)
    public.pop("tenant_id", None)
    public.pop("partition", None)
    return {**public, "scope": "workspace", "operator": False}


def list_workspaces(context: Any) -> dict[str, Any]:
    scope = workspace_scope.current()
    rows = directory(context, fresh=True)
    if scope != workspace_scope.ALL:
        rows = [r for r in rows if r["workspace_id"] == scope]
    with workspace_scope.pool():
        items = [_public(context, row) for row in rows]
    if scope != workspace_scope.ALL:
        for item in items:
            item.pop("tenant_id", None)
            item.pop("partition", None)
    return {"workspaces": items, "row_security": workspace_scope.REGION.enforced}


def describe(context: Any, workspace_id: str) -> dict[str, Any]:
    scope = workspace_scope.current()
    if scope not in (workspace_scope.ALL, workspace_id):
        raise UnknownWorkspace(f"Unknown workspace: {workspace_id}")
    row = _row(context, workspace_id)
    if row is None:
        row = next(
            (r for r in directory(context, fresh=True) if r["workspace_id"] == workspace_id), None
        )
    if row is None:
        raise UnknownWorkspace(f"Unknown workspace: {workspace_id}")
    with workspace_scope.pool():
        return _public(context, row)


def create(
    context: Any,
    workspace_id: str,
    *,
    name: str = "",
    tenant_id: str | None = None,
    home_kb: str | None = None,
    unit: str | None = None,
    actor: str = "",
) -> dict[str, Any]:
    _require_operator(context)
    workspace_id = (workspace_id or "").strip().lower()
    if not _ID.match(workspace_id) or not workspace_scope.valid(workspace_id):
        raise InvalidWorkspace(
            "A workspace id is 2-63 lowercase letters, digits and hyphens, starting with one "
            "of the first two."
        )
    tenant = (tenant_id or "").strip().lower() or None
    with workspace_scope.pool():
        if any(r["workspace_id"] == workspace_id for r in directory(context, fresh=True)):
            raise WorkspaceConflict(f"Workspace {workspace_id} already exists.")
        if tenant and workspace_of_tenant(context, tenant) is not None:
            raise WorkspaceConflict(f"Tenant {tenant} is already bound to a workspace.")
        try:
            workspace_rls.require_partition(context.state, workspace_id)
        except schema_check.PartitionMissing as missing:
            raise WorkspaceConflict(str(missing)) from missing
        if not unit:
            from pheasant.services import fleet

            unit = fleet.record_placement(context.config, workspace_id, tenant)
        context.state.execute(
            "INSERT INTO workspaces(workspace_id, name, tenant_id, home_kb, unit, status, "
            "is_default, created_at, created_by) VALUES(?,?,?,?,?,'active',0,?,?)",
            (workspace_id, name or workspace_id, tenant, home_kb, unit, _now(), actor or None),
        )
        with workspace_scope.system(), context.state.backend.schema_lock():
            workspace_rls.ensure_partitions(context.state, [workspace_id])
    invalidate()
    _audit(context, "workspace.create", workspace_id, {"tenant_id": tenant, "home_kb": home_kb})
    return describe(context, workspace_id)


def update(
    context: Any,
    workspace_id: str,
    *,
    name: str | None = None,
    tenant_id: str | None = None,
    home_kb: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    _require_operator(context)
    row = _row(context, workspace_id) or next(
        (r for r in directory(context, fresh=True) if r["workspace_id"] == workspace_id), None
    )
    if row is None:
        raise UnknownWorkspace(f"Unknown workspace: {workspace_id}")
    changes: dict[str, Any] = {}
    if name is not None:
        changes["name"] = name.strip() or workspace_id
    if tenant_id is not None:
        tenant = tenant_id.strip().lower() or None
        other = workspace_of_tenant(context, tenant) if tenant else None
        if other is not None and other["workspace_id"] != workspace_id:
            raise WorkspaceConflict(f"Tenant {tenant} is already bound to a workspace.")
        if tenant and row.get("is_default"):
            raise InvalidWorkspace("The region's default workspace is the operator tenant's.")
        changes["tenant_id"] = tenant
    if home_kb is not None:
        changes["home_kb"] = home_kb.strip() or None
    if status is not None:
        if status not in ("active", "suspended"):
            raise InvalidWorkspace("status is active or suspended.")
        if status != "active" and row.get("is_default"):
            raise InvalidWorkspace("The region's default workspace cannot be suspended.")
        changes["status"] = status
    if changes:
        assignments = ", ".join(f"{key}=?" for key in changes)
        context.state.execute(
            f"UPDATE workspaces SET {assignments} WHERE workspace_id=?",
            (*changes.values(), workspace_id),
        )
        invalidate()
        _audit(context, "workspace.update", workspace_id, changes)
    return describe(context, workspace_id)


def _audit(context: Any, action: str, workspace_id: str, details: dict[str, Any]) -> None:
    try:
        from pheasant.services import audit

        audit.record(context.state, action, "workspace", workspace_id, details=details)
    except Exception:
        pass


def place(context: Any, workspace_id: str, tenant_id: str | None = None) -> dict[str, Any]:
    _require_operator(context)
    from pheasant.services import fleet

    return fleet.place_workspace(context, workspace_id, tenant_id)
