from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any


def until(read: Callable[[], Any], ready: Callable[[Any], Any] = bool, seconds: float = 30) -> Any:
    deadline = time.monotonic() + seconds
    while not ready(found := read()) and time.monotonic() < deadline:
        time.sleep(0.05)
    return found
