from __future__ import annotations

from typing import Any


def units(page: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        unit
        for section in page.get("sections") or []
        for block in section.get("blocks") or []
        for unit in block.get("sentences") or []
    ]
