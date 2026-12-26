from __future__ import annotations

from pheasant.services.errors import InvalidRequest, ServiceError


class HistoryNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_AI_HISTORY_ITEM"

    def __init__(self, kind: str, name: str) -> None:
        super().__init__(f"No {kind} by that name or id in your AI history: {name}")


class HistoryChanged(ServiceError):
    status = 409
    code = "AI_HISTORY_CHANGED"

    def __init__(self, kind: str, name: str, revision: int) -> None:
        self.current = {"name": name, "revision": revision}
        super().__init__(
            f"That {kind} changed since you read it. It is now called “{name}” "
            f"(revision {revision}); read it again and retry."
        )


class HistoryOff(ServiceError):
    status = 409
    code = "AI_HISTORY_OFF"

    def __init__(self) -> None:
        super().__init__(
            "AI history is off for you. Switch a product on under "
            "Captures and research, AI history, Products."
        )


class ImportHeld(InvalidRequest):
    code = "AI_HISTORY_IMPORT_HELD"
