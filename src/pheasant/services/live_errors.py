"""Live sources' refusals, re-exported by ``services/errors.py``.

Kept beside it because that module is at its size ceiling; the readiness
contract reads every refusal from ``services.errors``, so these are in its
code table all the same.
"""

from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = ["LiveSourcesOff", "LiveSourceUnavailable", "LiveKeyTaken", "LiveToolNotAllowed"]


class LiveSourcesOff(ServiceError):
    """Live search is switched off for the region, and the call asked for it."""

    status = 409
    code = "LIVE_SOURCES_OFF"

    def __init__(self) -> None:
        super().__init__(
            "Live sources are switched off for this knowledge base; an admin can turn "
            "them on with live_sources(action='on') or PUT /live-sources/settings"
        )


class LiveSourceUnavailable(ServiceError):
    """The live source could not be reached or did not answer in time."""

    status = 502
    code = "LIVE_SOURCE_UNAVAILABLE"
    retryable = True

    def __init__(self, name: str, reason: str) -> None:
        super().__init__(f"Live source {name} did not answer: {reason}")
        self.name = name


class LiveKeyTaken(ServiceError):
    """The @key a live source would take is a keyword or another source's key."""

    status = 409
    code = "LIVE_KEY_TAKEN"

    def __init__(self, key: str, holder: str) -> None:
        super().__init__(f"@{key} is already {holder}; register with another key")
        self.key = key


class LiveToolNotAllowed(ServiceError):
    """A named tool changes the far system, or is not on the source's allow-list."""

    status = 422
    code = "LIVE_TOOL_NOT_ALLOWED"

    def __init__(self, tool: str) -> None:
        super().__init__(
            f"{tool} is not a tool pheasant may call: live sources are read with read tools only"
        )
