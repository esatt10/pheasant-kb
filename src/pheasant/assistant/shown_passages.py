from __future__ import annotations

from typing import Any

MOST_SHOWN = 8
PREVIEW_CHARS = 240


def _preview(text: Any) -> str:
    flat = " ".join(str(text or "").split())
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
