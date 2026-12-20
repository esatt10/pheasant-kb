from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = ["UnknownStewardSuggestion"]


class UnknownStewardSuggestion(ServiceError):
    status = 404
    code = "UNKNOWN_STEWARD_SUGGESTION"

    def __init__(self, suggestion_id: str) -> None:
        super().__init__(f"Unknown steward suggestion: {suggestion_id}")
        self.suggestion_id = suggestion_id
