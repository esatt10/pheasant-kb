from __future__ import annotations

from typing import Any

from pheasant.persistence import size_limit
from pheasant.registry.kb_names import owner_of
from pheasant.telemetry import spend


def blocks(
    config: Any, state: Any, mode: str, source_name: str = "", *, meaning_waits: bool = False
) -> dict[str, Any] | None:
    kb_id = owner_of(source_name, getattr(config, "knowledge_base_id", ""))
    if full := size_limit.blocks(config, state, mode, source_name, kb_id):
        return full
    if any(s.name == source_name and s.type.value == "pack" for s in config.sources):
        return None
    if meaning_waits:
        return None
    return spend.blocks(config, mode, source_name)
