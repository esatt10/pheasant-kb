from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pheasant.services.errors import ServiceError, SourceNotFound, UnknownKnowledgeBase

__all__ = [
    "ServiceContext",
    "ServiceError",
    "SourceNotFound",
    "UnknownKnowledgeBase",
]


@dataclass(frozen=True)
class ServiceContext:
    config: Any
    state: Any
    searcher: Any
    graph: Any = None
    engine: Any = None
    landing: Any = None
    indexing: Any = None
    desk: Any = None
    commands: Any = None

    def landing_zone(self) -> Any:
        if self.landing is not None:
            return self.landing
        from pheasant.ingestion.landing_service import landing_zone_for_config

        return landing_zone_for_config(self.config)

    def knowledge_base(self, requested: str | None = None) -> str:
        from pheasant.services import kb_scope

        return kb_scope.resolve(self, requested)
