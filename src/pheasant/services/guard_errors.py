"""The content guard's refusal, re-exported by ``services/errors.py``.

Kept beside it because that module is at its size ceiling; the readiness
contract reads every refusal from ``services.errors``, so this is in its code
table all the same.
"""

from __future__ import annotations

from pheasant.services.errors import InvalidRequest

__all__ = ["ContentGuardBlocked"]


class ContentGuardBlocked(InvalidRequest):
    """A submission whose text the content guard's policy blocks.

    Its own code, like ``CORPUS_DENYLISTED``, because a caller has to tell a
    document that must not enter this knowledge base as it stands (remove the
    sensitive value, or ask an Admin to change the policy) from a malformed
    request. The message names what was found, never the value.
    """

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
