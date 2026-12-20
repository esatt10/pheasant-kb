from __future__ import annotations

from pheasant.persistence import size_limit
from pheasant.services import ServiceContext
from pheasant.services.errors import KnowledgeBaseFull


def require_room(context: ServiceContext, kb_id: str | None = None) -> None:
    if kb_id is None:
        try:
            kb_id = context.knowledge_base()
        except Exception:  # noqa: BLE001 - an unknown one is refused by the operation itself
            kb_id = None
    full = size_limit.reached(context.config, context.state, kb_id)
    if full is not None:
        raise KnowledgeBaseFull(full["indexed_bytes"], full["limit_gb"])
