from __future__ import annotations

import weakref
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pheasant.services.errors import InvalidRequest

_HELD: dict[int, Desk] = {}


@dataclass
class Desk:
    jobs: Any = None
    calls: dict[str, Callable[..., Mapping[str, Any]]] = field(default_factory=dict)

    def do(self, call: str, *given: Any, **named: Any) -> Mapping[str, Any]:
        if (run := self.calls.get(call)) is None:
            raise InvalidRequest("This works only where the app itself runs. Ask again in the app.")
        try:
            return run(*given, **named) or {}
        except Exception as exc:
            detail = getattr(exc, "detail", None)
            if detail is None or not hasattr(exc, "status_code"):
                raise
            raise InvalidRequest(str(detail)) from exc


def of(config: Any) -> Desk:
    key = id(config)
    if key not in _HELD:
        _HELD[key] = Desk()
        weakref.finalize(config, _HELD.pop, key, None)
    return _HELD[key]
