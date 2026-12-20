from __future__ import annotations

import re
from collections.abc import Callable

_FENCED = re.compile(r"(```.*?(?:```|$))", re.S)


def outside_code(text: str, change: Callable[[str], str]) -> str:
    parts = _FENCED.split(text or "")
    return "".join(part if part.startswith("```") else change(part) for part in parts)
