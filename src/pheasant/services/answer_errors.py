from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = ["UnknownConflict"]


class UnknownConflict(ServiceError):
    status = 404
    code = "UNKNOWN_CONFLICT"

    def __init__(self, conflict_id: str) -> None:
        super().__init__(f"Unknown conflict: {conflict_id}")
        self.conflict_id = conflict_id
