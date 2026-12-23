from __future__ import annotations

from pheasant.services.errors import ServiceError


class HistoryOff(ServiceError):
    status = 409
    code = "HISTORY_OFF"

    def __init__(self) -> None:
        super().__init__(
            "this region keeps no past versions, so as_of cannot be answered: set "
            "storage.history.enabled: true and restart; history starts from then"
        )


class PastPagesUnavailable(ServiceError):
    status = 409
    code = "PAST_PAGES_UNAVAILABLE"

    def __init__(self, reason: str) -> None:
        super().__init__(f"past pages could not be read from Exa: {reason}")


__all__ = ["HistoryOff", "PastPagesUnavailable"]
