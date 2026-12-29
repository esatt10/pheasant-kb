from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pheasant.services.errors import InvalidRequest

_KEPT = "_pheasant_desk"


@dataclass
class Desk:
    jobs: Any = None
    calls: dict[str, Callable[..., Mapping[str, Any]]] = field(default_factory=dict)

    def __deepcopy__(self, _memo: Any) -> Desk:
        return self

    def __reduce__(self) -> tuple[type[Desk], tuple[()]]:
        return Desk, ()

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
    return vars(config).setdefault(_KEPT, Desk())
