from __future__ import annotations

import logging
from importlib import import_module
from importlib.metadata import entry_points

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "pheasant.connectors"

_programmatic: dict[str, type] = {}
_entry_point_cache: dict[str, type] | None = None
FIRST_PARTY = {"media_links": "pheasant.media.link_connector:MediaLinksConnector"}


def _is_connector_class(obj: object) -> bool:
    from pheasant.sync.connectors import SourceConnector

    return isinstance(obj, type) and issubclass(obj, SourceConnector)


def register_connector_class(type_name: str, connector_class: type) -> None:
    if not type_name or not isinstance(type_name, str):
        raise ValueError("connector type_name must be a non-empty string")
    if not _is_connector_class(connector_class):
        raise TypeError(
            f"{connector_class!r} is not a SourceConnector subclass; "
            "connector plugins must subclass pheasant.sync.connectors.SourceConnector"
        )
    _programmatic[type_name] = connector_class


def _load_entry_points() -> dict[str, type]:
    global _entry_point_cache
    if _entry_point_cache is None:
        loaded: dict[str, type] = {}
        for ep in entry_points(group=ENTRY_POINT_GROUP):
            try:
                obj = ep.load()
            except Exception:
                logger.warning("connector plugin %r failed to import; skipping", ep.name)
                continue
            if not _is_connector_class(obj):
                logger.warning(
                    "connector plugin %r is not a SourceConnector subclass; skipping", ep.name
                )
                continue
            loaded[ep.name] = obj
        _entry_point_cache = loaded
    return _entry_point_cache


def get_connector_class(type_name: str) -> type | None:
    if type_name in _programmatic:
        return _programmatic[type_name]
    if type_name in FIRST_PARTY:
        module, _, name = FIRST_PARTY[type_name].partition(":")
        return getattr(import_module(module), name)
    return _load_entry_points().get(type_name)


def list_connector_types() -> list[str]:
    return sorted(set(_load_entry_points()) | set(_programmatic) | set(FIRST_PARTY))


def reset_connector_registry() -> None:
    global _entry_point_cache
    _programmatic.clear()
    _entry_point_cache = None
