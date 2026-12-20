from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = ["EntityNotFound"]


class EntityNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_ENTITY"

    def __init__(self, entity: str) -> None:
        super().__init__(f"Unknown entity: {entity}")
        self.entity = entity
