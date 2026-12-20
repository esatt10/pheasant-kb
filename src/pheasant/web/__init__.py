from __future__ import annotations

from collections.abc import Callable

Getter = Callable[[str, dict, float], tuple[int, dict, bytes]]


def default_getter() -> Getter:
    from pheasant.sync.web_discovery import _get

    return _get
