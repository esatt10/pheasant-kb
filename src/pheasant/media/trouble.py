from __future__ import annotations


class Trouble(RuntimeError):
    def __init__(self, reason: str, code: str = "failed") -> None:
        super().__init__(reason)
        self.reason = reason
        self.code = code


class Unreadable(Trouble): ...


class Later(Trouble):
    def __init__(self, reason: str, seconds: float, code: str = "waiting") -> None:
        super().__init__(reason, code)
        self.seconds = float(seconds)


class NotConnected(Trouble):
    def __init__(self, reason: str) -> None:
        super().__init__(reason, "not_connected")
