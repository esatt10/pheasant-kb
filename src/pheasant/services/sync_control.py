from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pheasant.services import ServiceContext, kb_scope
from pheasant.services.errors import SourceNotFound, SyncNotRunning
from pheasant.sync.cancellation import cancel_source


@dataclass(frozen=True)
class CancelSyncRequest:
    source_name: str
    knowledge_base: str | None = None
    requested_by: str = ""
    reason: str = ""


def cancel_sync(context: ServiceContext, request: CancelSyncRequest) -> dict[str, Any]:
    from pheasant.security.authorization import require_permission

    require_permission("sources.manage")
    kb_id = context.knowledge_base(request.knowledge_base)
    name = str(request.source_name or "").strip()
    if not name or not _registered(context, name):
        raise SourceNotFound(name or "(no source named)")
    kb_scope.require_source(context, kb_id, name)
    reached = cancel_source(
        context.state,
        name,
        requested_by=request.requested_by or "a caller",
        reason=str(request.reason or "").strip(),
    )
    if reached is None:
        raise SyncNotRunning(name)
    run = reached["run"]
    queued = reached["requests"]
    first = run or (queued[0] if queued else {})
    return {
        "knowledge_base": kb_id,
        "source_name": name,
        "status": "cancel_requested",
        "stage": "running" if run else "queued",
        "first_request": bool(reached["first_request"]),
        "requested_by": first.get("cancel_requested_by"),
        "requested_at": first.get("cancel_requested_at"),
        "reason": first.get("cancel_reason"),
        "run": (
            {
                "run_id": run.get("run_id"),
                "owner": run.get("owner"),
                "started_at": run.get("started_at"),
            }
            if run
            else None
        ),
        "queued": [
            {
                "request_id": row.get("id"),
                "task_id": row.get("task_id"),
                "mode": row.get("mode"),
                "requested_at": row.get("requested_at"),
                "state": row.get("state"),
            }
            for row in queued
        ],
    }


def _registered(context: ServiceContext, name: str) -> bool:
    if context.state.source_removed(name):
        return False
    if context.state.get_source(name):
        return True
    return any(source.name == name for source in context.config.sources)
