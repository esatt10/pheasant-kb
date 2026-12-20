from __future__ import annotations

from pheasant.services.errors import InvalidRequest

__all__ = ["ContentGuardBlocked"]


class ContentGuardBlocked(InvalidRequest):
    status = 403
    code = "CONTENT_GUARD_BLOCKED"

    def __init__(self, relative: str, detectors: list[str]) -> None:
        super().__init__(
            f"Refused: {relative} holds sensitive content this knowledge base blocks "
            f"({', '.join(sorted(set(detectors))) or 'policy'}). Remove it and submit again, "
            "or ask an Admin to change the content guard policy."
        )
        self.relative_path = relative
        self.detectors = sorted(set(detectors))
