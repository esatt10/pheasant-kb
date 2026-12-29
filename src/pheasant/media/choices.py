from __future__ import annotations

import json
from dataclasses import asdict, replace
from typing import Any

from pheasant.config.media import PER_KB, MediaSettings
from pheasant.persistence import workspace_rls
from pheasant.registry.kb_names import owner_of

SECTION = "media"


def _row(state: Any, kb_id: str) -> dict[str, Any]:
    rows = state.rows(
        "SELECT data_json FROM region_settings WHERE kb_id=? AND section=?", (kb_id, SECTION)
    )
    try:
        held = json.loads(rows[0]["data_json"] or "{}") if rows else {}
    except ValueError:
        held = {}
    return {name: held[name] for name in PER_KB if name in held} if isinstance(held, dict) else {}


def for_kb(config: Any, state: Any, kb_id: str) -> MediaSettings:
    base = config.ingestion.media
    configured = config.knowledge_base_id
    workspace = (
        configured
        if kb_id == configured
        else workspace_rls.workspace_of_kb(state, kb_id, configured)
    )
    held = _row(state, workspace)
    if kb_id != workspace:
        held.update(_row(state, kb_id))
    if not held:
        return base
    try:
        return replace(base, **{name: held[name] for name in held})
    except (TypeError, ValueError):
        return base


def for_source(config: Any, state: Any, source_name: str) -> tuple[MediaSettings, str]:
    kb_id = owner_of(source_name, config.knowledge_base_id)
    return for_kb(config, state, kb_id), kb_id


def as_dict(settings: MediaSettings) -> dict[str, Any]:
    held = asdict(settings)
    return {name: held[name] for name in PER_KB}
