"""Refusals of conflict review, re-exported by ``services/errors.py``.

Kept beside it because that module is at its size ceiling; the readiness
contract reads every refusal from ``services.errors``, so these are in its
code table all the same.
"""

from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = ["UnknownConflict"]


class UnknownConflict(ServiceError):
    """A conflict id no answer of this knowledge base has recorded."""

    status = 404
    code = "UNKNOWN_CONFLICT"

    def __init__(self, conflict_id: str) -> None:
        super().__init__(f"Unknown conflict: {conflict_id}")
        self.conflict_id = conflict_id
