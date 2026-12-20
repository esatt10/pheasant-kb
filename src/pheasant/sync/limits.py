from __future__ import annotations

from typing import Any

from pheasant.persistence import size_limit
from pheasant.registry.kb_names import owner_of
from pheasant.telemetry import spend


def blocks(config: Any, state: Any, mode: str, source_name: str = "") -> dict[str, Any] | None:
    kb_id = owner_of(source_name, getattr(config, "knowledge_base_id", ""))
    return size_limit.blocks(config, state, mode, source_name, kb_id) or spend.blocks(
        config, mode, source_name
    )
