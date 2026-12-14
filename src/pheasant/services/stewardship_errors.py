"""Refusals of stewardship, re-exported by ``services/errors.py``.

Kept beside it because that module is at its size ceiling; the readiness
contract reads every refusal from ``services.errors``, so these are in its
code table all the same.
"""

from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = ["UnknownStewardSuggestion"]


class UnknownStewardSuggestion(ServiceError):
    """A steward suggestion id this knowledge base never made."""

    status = 404
    code = "UNKNOWN_STEWARD_SUGGESTION"

    def __init__(self, suggestion_id: str) -> None:
        super().__init__(f"Unknown steward suggestion: {suggestion_id}")
        self.suggestion_id = suggestion_id
