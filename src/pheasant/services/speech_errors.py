from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = ["SpeechLimit", "SpeechLinkUsed", "SpeechNotConfigured", "SpeechUnavailable"]


class SpeechNotConfigured(ServiceError):
    status = 503
    code = "SPEECH_NOT_CONFIGURED"

    def __init__(self, reason: str) -> None:
        super().__init__(f"Listen is off here: {reason}")
        self.reason = reason


class SpeechUnavailable(ServiceError):
    status = 503
    code = "SPEECH_UNAVAILABLE"
    retryable = True


class SpeechLimit(ServiceError):
    status = 429
    code = "SPEECH_DAILY_LIMIT"

    def __init__(self, minutes: float) -> None:
        super().__init__(
            f"You have used today's {minutes:g} minutes of new speech. Anything you already "
            "played still plays."
        )


class SpeechLinkUsed(ServiceError):
    status = 404
    code = "SPEECH_LINK_USED"

    def __init__(self) -> None:
        super().__init__("This audio link has been used or has expired. Ask for a new one.")
