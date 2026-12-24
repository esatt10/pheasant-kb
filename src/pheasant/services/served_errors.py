from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = [
    "CitationGone",
    "GrantEnded",
    "GrantPaused",
    "GrantWaiting",
    "InvitationClosed",
    "OriginNoFiles",
    "OriginNotShareable",
    "OriginWithdrawn",
    "PersonRequired",
    "ServedLimit",
    "ServedNotKeepable",
    "ServedOnlyAnswers",
    "ServedQueryOnly",
    "ServedUnreachable",
    "UnknownGrant",
]


class UnknownGrant(ServiceError):
    status = 404
    code = "UNKNOWN_GRANT"

    def __init__(self, grant_id: str) -> None:
        super().__init__(f"No grant {grant_id!r} here")


class InvitationClosed(ServiceError):
    status = 410
    code = "INVITATION_CLOSED"

    def __init__(self) -> None:
        super().__init__(
            "This invitation was used, ended or is older than 7 days. Ask for a new one"
        )


class PersonRequired(ServiceError):
    status = 403
    code = "PERSON_REQUIRED"

    def __init__(self, what: str) -> None:
        super().__init__(f"{what} needs a signed-in person. An agent can only prepare it")


class GrantWaiting(ServiceError):
    status = 409
    code = "GRANT_WAITING"

    def __init__(self, name: str) -> None:
        super().__init__(
            f"{name} answers once whoever invited you confirms your company. Nothing was sent"
        )


class GrantPaused(ServiceError):
    status = 409
    code = "GRANT_PAUSED"

    def __init__(self, name: str) -> None:
        super().__init__(f"{name} is paused by the company that serves it. Ask them to resume it")


class GrantEnded(ServiceError):
    status = 403
    code = "GRANT_ENDED"

    def __init__(self, name: str) -> None:
        super().__init__(
            f"Access to {name} has ended, so nothing was sent. Earlier answers stay readable. Ask "
            "the company that served it for a new invitation"
        )


class ServedLimit(ServiceError):
    status = 429
    code = "SERVED_LIMIT"
    retryable = True

    def __init__(self, name: str, what: str, resets_at: str) -> None:
        super().__init__(
            f"{name} has reached its limit of {what}. It resets at {resets_at}; the company that "
            "serves it was told and can raise it"
        )
        self.resets_at = resets_at


class ServedUnreachable(ServiceError):
    status = 503
    code = "SERVED_UNREACHABLE"
    retryable = True

    def __init__(self, name: str) -> None:
        super().__init__(f"{name} did not answer. Try again in a moment")


class ServedQueryOnly(ServiceError):
    status = 403
    code = "SERVED_QUERY_ONLY"

    def __init__(self, name: str) -> None:
        super().__init__(
            f"{name} is served by someone else. You can describe it, search it, ask it and open a "
            "cited passage. Nothing else is open to you"
        )


class ServedNotKeepable(ServiceError):
    status = 403
    code = "SERVED_NOT_KEEPABLE"

    def __init__(self, name: str, message: str | None = None) -> None:
        super().__init__(
            message
            or f"{name} is served by someone else, so it cannot be packed or served on. An answer "
            "from it can be saved"
        )


class ServedOnlyAnswers(ServiceError):
    status = 403
    code = "SERVED_ONLY_ANSWERS"

    def __init__(self, name: str) -> None:
        super().__init__(f"{name} gives written answers only, so its passages do not open")


class OriginNoFiles(ServiceError):
    status = 409
    code = "ORIGIN_NO_FILES"

    def __init__(self, name: str) -> None:
        super().__init__(
            f"{name} is served by someone else, so its files are not listed here. Include it whole"
        )


class OriginNotShareable(ServiceError):
    status = 409
    code = "ORIGIN_NOT_SHAREABLE"


class OriginWithdrawn(ServiceError):
    status = 409
    code = "ORIGIN_WITHDRAWN"


class CitationGone(ServiceError):
    status = 410
    code = "CITATION_GONE"

    def __init__(self) -> None:
        super().__init__("That passage is no longer served")
