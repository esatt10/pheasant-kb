from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from pheasant.services import ServiceContext


def every(context: ServiceContext, who: str) -> Iterator[tuple[Any, dict[str, Any]]]:
    from pheasant.extensions import installed_extensions

    for extension in installed_extensions():
        if extension.places is None:
            continue
        for place in extension.places.reachable(context, who):
            yield extension, {**dict(place), "extension": extension.id}


def listed(context: ServiceContext, who: str) -> list[dict[str, Any]]:
    return [place for _extension, place in every(context, who)]


def find(context: ServiceContext, who: str, name: str) -> dict[str, Any] | None:
    wanted = str(name or "").strip().lstrip("#").lower()
    for extension, place in every(context, who):
        if wanted and wanted in {str(place["id"]).lower(), str(place["label"]).lstrip("#").lower()}:
            count = extension.places.people
            return {**place, "people": count(context, str(place["id"])) if count else None}
    return None


def post(context: ServiceContext, who: str, place: dict[str, Any], text: str) -> None:
    for extension, known in every(context, who):
        if known["extension"] == place.get("extension") and known["id"] == place.get("id"):
            extension.places.post(context, str(place["id"]), text)
            return
    raise ValueError(f"{place.get('label') or 'this place'} can no longer be reached")


class PostRefused(ValueError): ...


def unclear(error: BaseException) -> bool:
    return not isinstance(error, ValueError)
