from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = [
    "CompositionNeedsOwner",
    "CompositionNotSaved",
    "NothingToShare",
    "PackAclUnmapped",
    "PackAlreadyOpen",
    "PackKeyUnavailable",
    "PackModeUnavailable",
    "PackNeedsUpgrade",
    "PackPrivate",
    "PackRefused",
    "PackSignerUnknown",
    "PackTooLarge",
    "PackUnverified",
    "TaskNotShareable",
    "UnknownPack",
]


class PackUnverified(ServiceError):
    status = 422
    code = "PACK_UNVERIFIED"


class PackSignerUnknown(ServiceError):
    status = 403
    code = "PACK_SIGNER_UNKNOWN"

    def __init__(self, publisher: str, fingerprint: str) -> None:
        super().__init__(
            f"This pack is signed by {publisher or 'someone'} with key {fingerprint}, which this "
            "workspace has not trusted yet. An Admin checks the fingerprint with the publisher "
            "and trusts it once"
        )


class PackNeedsUpgrade(ServiceError):
    status = 409
    code = "PACK_NEEDS_UPGRADE"


class PackPrivate(ServiceError):
    status = 403
    code = "PACK_PRIVATE"


class PackAclUnmapped(ServiceError):
    status = 409
    code = "PACK_ACL_UNMAPPED"


class PackRefused(ServiceError):
    status = 422
    code = "PACK_REFUSED"


class PackKeyUnavailable(ServiceError):
    status = 503
    code = "PACK_KEY_UNAVAILABLE"


class PackAlreadyOpen(ServiceError):
    status = 409
    code = "PACK_ALREADY_OPEN"

    def __init__(self, kb_id: str) -> None:
        super().__init__(
            f"This pack is already open here as {kb_id!r}. Use that one, or send again=true to "
            "open a second copy"
        )
        self.kb_id = kb_id


class PackTooLarge(ServiceError):
    status = 507
    code = "PACK_TOO_LARGE"

    def __init__(self, needed: int, free: int, where: str) -> None:
        super().__init__(
            f"This pack needs about {needed / 1e6:,.1f} MB and {where} has {free / 1e6:,.1f} MB "
            "free. Nothing was written"
        )


class PackModeUnavailable(ServiceError):
    status = 501
    code = "PACK_MODE_UNAVAILABLE"

    def __init__(self, mode: str) -> None:
        super().__init__(f"Opening a pack as {mode!r} is not available yet; open it as a copy")


class TaskNotShareable(ServiceError):
    status = 409
    code = "TASK_NOT_SHAREABLE"

    def __init__(self, name: str) -> None:
        super().__init__(
            f"{name} is a temporary task and expires. Save it as a composition, then share that"
        )


class CompositionNeedsOwner(ServiceError):
    status = 409
    code = "COMPOSITION_NEEDS_OWNER"

    def __init__(self, name: str) -> None:
        super().__init__(
            f"{name} was made with this region's shared key, so nobody is behind it to ask the "
            "owners of its parts. Build it again signed in, then share that one"
        )


class CompositionNotSaved(ServiceError):
    status = 409
    code = "COMPOSITION_NOT_SAVED"

    def __init__(self, name: str) -> None:
        super().__init__(f"{name} is not saved yet. Save it, then share it")


class NothingToShare(ServiceError):
    status = 409
    code = "NOTHING_TO_SHARE"

    def __init__(self, why: str) -> None:
        super().__init__(f"No document here may leave in a pack: {why}")


class UnknownPack(ServiceError):
    status = 404
    code = "UNKNOWN_PACK"

    def __init__(self, reference: str) -> None:
        super().__init__(f"No pack {reference!r} here; it may have been deleted")


def from_fault(fault: Exception) -> ServiceError:
    by_code = {
        found.code: found for found in (PackUnverified, PackNeedsUpgrade, PackPrivate, PackRefused)
    }
    by_code[PackKeyUnavailable.code] = PackKeyUnavailable
    return by_code.get(str(getattr(fault, "code", "")), PackRefused)(str(fault))
