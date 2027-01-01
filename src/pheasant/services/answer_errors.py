from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = ["UnknownAnswerCheck", "UnknownConflict"]


class UnknownAnswerCheck(ServiceError):
    status = 404
    code = "UNKNOWN_ANSWER_CHECK"

    def __init__(self, run_id: str) -> None:
        super().__init__(
            f"No late checks are kept for answer {run_id}. They are kept for an hour, for the "
            "person who asked"
        )
        self.run_id = run_id


class UnknownConflict(ServiceError):
    status = 404
    code = "UNKNOWN_CONFLICT"

    def __init__(self, conflict_id: str) -> None:
        super().__init__(f"Unknown conflict: {conflict_id}")
        self.conflict_id = conflict_id
