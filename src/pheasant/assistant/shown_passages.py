from __future__ import annotations

import re
from typing import Any

MOST_SHOWN = 8
PREVIEW_CHARS = 240
_MARKS = (
    (re.compile(r"!\[[^\]\n]{0,400}\]\([^)\n]{0,400}\)"), " "),
    (re.compile(r"\[([^\]\n]{1,400})\]\([^)\n]{0,400}\)"), r"\1"),
    (re.compile(r"^#{1,6} +", re.M), ""),
    (re.compile(r"\*\*|`"), ""),
)


def _preview(text: Any) -> str:
    said = str(text or "")
    for mark, instead in _MARKS:
        said = mark.sub(instead, said)
    flat = " ".join(said.split())
    return flat if len(flat) <= PREVIEW_CHARS else flat[:PREVIEW_CHARS].rstrip() + "…"


def shown(passages: list[Any]) -> dict[str, Any]:
    items = [
        {
            "title": one.title,
            "source_id": one.source_id,
            "relative_path": one.relative_path,
            "node_id": one.node_id,
            "chunk_id": one.chunk_id,
            "heading_path": one.heading_path,
            "preview": _preview(one.snippet),
        }
        for one in passages[:MOST_SHOWN]
    ]
    return {"found": len(passages), "passages": items}
