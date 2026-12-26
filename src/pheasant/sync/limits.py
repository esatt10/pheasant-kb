from __future__ import annotations

from typing import Any

from pheasant.persistence import size_limit
from pheasant.registry.kb_names import owner_of
from pheasant.telemetry import spend
from pheasant.upkeep import pressure


def blocks(
    config: Any, state: Any, mode: str, source_name: str = "", *, meaning_waits: bool = False
) -> dict[str, Any] | None:
    kb_id = owner_of(source_name, getattr(config, "knowledge_base_id", ""))
    if short := _no_disk(config, state, mode, source_name):
        return short
    if full := size_limit.blocks(config, state, mode, source_name, kb_id):
        return full
    if any(s.name == source_name and s.type.value == "pack" for s in config.sources):
        return None
    if meaning_waits:
        return None
    return spend.blocks(config, mode, source_name)


def _no_disk(config: Any, state: Any, mode: str, source_name: str) -> dict[str, Any] | None:
    if mode not in size_limit.GROWING_MODES:
        return None
    if why := pressure.refused(config):
        return {"reason": "disk almost full", "detail": why}
    why = pressure.paused(config)
    if why is None:
        return None
    first = not state.rows("SELECT 1 FROM artifacts WHERE source_id=? LIMIT 1", (source_name,))
    if mode == "full" or first:
        return {"reason": "disk filling up", "detail": why}
    return None
