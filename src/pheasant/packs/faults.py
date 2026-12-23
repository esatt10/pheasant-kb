from __future__ import annotations


class PackFault(RuntimeError):
    code = "PACK_REFUSED"


class Unverified(PackFault):
    code = "PACK_UNVERIFIED"

    def __init__(self, layer: str, why: str) -> None:
        super().__init__(f"The pack failed its checks at {layer}: {why}. Nothing was written")
        self.layer = layer


class NeedsUpgrade(PackFault):
    code = "PACK_NEEDS_UPGRADE"

    def __init__(self, needed: str) -> None:
        super().__init__(
            f"This pack was made by a newer pheasant (it needs {needed}). Update this region first"
        )


class Refused(PackFault):
    code = "PACK_REFUSED"

    def __init__(self, why: str) -> None:
        super().__init__(f"This file is not a safe knowledge pack: {why}")


class Private(PackFault):
    code = "PACK_PRIVATE"


class KeyUnavailable(PackFault):
    code = "PACK_KEY_UNAVAILABLE"


class KeyWithdrawn(PackFault):
    code = "PACK_KEY_WITHDRAWN"


class Unreachable(PackFault):
    code = "PACK_FEED_UNREACHABLE"
