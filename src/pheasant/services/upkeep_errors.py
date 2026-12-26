from __future__ import annotations

from pheasant.services.errors import ServiceError


class DiskFull(ServiceError):
    status = 507
    code = "DISK_FULL"
    retryable = True

    def __init__(self, sentence: str, needed_gb: float) -> None:
        super().__init__(
            f"You can still ask and delete. New content waits: {sentence}. "
            f"It starts again once about {needed_gb:.1f} GB more is free."
        )
        self.needed_gb = needed_gb


class DiskLow(ServiceError):
    status = 507
    code = "DISK_LOW"
    retryable = True

    def __init__(self, sentence: str) -> None:
        super().__init__(f"Asking and small changes still work. Exports wait: {sentence}.")


class UnknownHeldItem(ServiceError):
    status = 404
    code = "UNKNOWN_HELD_ITEM"

    def __init__(self, item_id: str) -> None:
        super().__init__(f"There is no held item {item_id!r}.")


class HeldItemGone(ServiceError):
    status = 410
    code = "HELD_ITEM_GONE"

    def __init__(self, label: str) -> None:
        super().__init__(f"{label} was already removed, so it can't be restored.")


class NewerCopyInPlace(ServiceError):
    status = 409
    code = "NEWER_COPY_IN_PLACE"

    def __init__(self, label: str) -> None:
        super().__init__(f"{label} has a newer copy in place, so nothing was put back.")


class PreviewNeeded(ServiceError):
    status = 400
    code = "PREVIEW_NEEDED"

    def __init__(self) -> None:
        super().__init__("Open a preview first, then send its id as preview_id with apply.")


class PersonNeeded(ServiceError):
    status = 403
    code = "PERSON_NEEDED"

    def __init__(self, link: str) -> None:
        super().__init__(
            f"Only a person can start a tidy or remove a held item early. Give them this link: "
            f"{link}"
        )
        self.link = link
