from __future__ import annotations

import itertools
import threading
import weakref
from typing import Any

_COUNTER = itertools.count(1)
_LOCK = threading.Lock()
_HELD: weakref.WeakKeyDictionary[Any, int] = weakref.WeakKeyDictionary()
_ATTRIBUTE = "_pheasant_cache_key"


def of(obj: Any) -> int:
    held = getattr(obj, _ATTRIBUTE, None)
    if held is not None:
        return held
    with _LOCK:
        held = getattr(obj, _ATTRIBUTE, None)
        if held is not None:
            return held
        try:
            return _HELD[obj]
        except (KeyError, TypeError):
            pass
        value = next(_COUNTER)
        try:
            object.__setattr__(obj, _ATTRIBUTE, value)
        except (AttributeError, TypeError):
            try:
                _HELD[obj] = value
            except TypeError:
                return id(obj)
        return value
