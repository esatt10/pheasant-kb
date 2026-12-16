"""Bounded, read-only previews for a single source sync."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, kb_scope
from pheasant.services.errors import InvalidRequest, SourceNotFound


@dataclass(frozen=True)
class SyncPreviewRequest:
    source_name: str
    knowledge_base: str | None = None
    mode: str = "incremental"


def preview(context: ServiceContext, request: SyncPreviewRequest) -> dict[str, Any]:
    """Describe a sync without starting it or contacting its source."""
    require_permission("sources.manage")
    kb = context.knowledge_base(request.knowledge_base)
    name = str(request.source_name or "").strip()
    if request.mode not in {"incremental", "full"}:
        raise InvalidRequest("mode must be incremental or full")
    if not name or context.state.source_removed(name):
        raise SourceNotFound(name or "(no source named)")
    row = context.state.get_source(name)
    configured = next((s for s in context.config.sources if s.name == name), None)
    if not row and configured is None:
        raise SourceNotFound(name)
    kb_scope.require_source(context, kb, name)
    config = (row or {}).get("config_json") or (configured.model_dump_json() if configured else "")
    enabled = (row or {}).get("enabled", getattr(configured, "enabled", True))
    if not enabled:
        raise InvalidRequest("source is disabled")
    source_type = str((row or {}).get("type") or getattr(configured, "type", "unknown"))
    payload = {
        "knowledge_base": kb,
        "source_name": name,
        "mode": request.mode,
        "source_type": source_type,
        "enabled": bool(enabled),
        "config": config,
    }
    token = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return {
        "knowledge_base": kb,
        "source_name": name,
        "source_type": source_type,
        "mode": request.mode,
        "preview_token": token,
        "steps": [
            "Read the selected source",
            "Index changed documents",
            "Update search and graph state",
        ],
        "duration": "unknown",
        "calls": "unknown",
        "web": "Source access may contact remote services; exact calls are unknown.",
        "writes": (
            "Updates index, graph, checkpoints and operational state; "
            "source effects depend on its connector."
        ),
        "limitations": [
            "Estimates are not measured; actual work depends on the source and configuration.",
            "Preview and Stop cover source syncs; other jobs have their own controls.",
        ],
    }


def run(context: ServiceContext, request: SyncPreviewRequest, preview_token: str, start) -> dict:
    """Recheck the preview before calling the existing sync starter."""
    current = preview(context, request)
    if not preview_token or current["preview_token"] != preview_token:
        raise InvalidRequest("preview changed; preview the sync again")
    return {
        "knowledge_base": current["knowledge_base"],
        "source_name": current["source_name"],
        **start(current["knowledge_base"], current["source_name"], request.mode),
    }
