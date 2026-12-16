"""Preserve the evidence selection when changing visual type."""

from __future__ import annotations


def redraw_handle(request: str, citations: list[dict], knowledge_base: str | None) -> dict:
    """What a viewer needs to redraw the same passages in another shape.

    ``create_visual`` with these passages and a different ``kind`` — on MCP
    or HTTP — draws the same evidence without a new search, so switching a
    flow to a timeline cannot quietly change what it is a picture of.
    """

    from pheasant.assistant.visual_specs import KINDS

    node_ids: list[str] = []
    for citation in citations:
        node_id = citation.get("chunk_id") or citation.get("node_id")
        if node_id and str(node_id) not in node_ids:
            node_ids.append(str(node_id))
    return {
        "request": request,
        "node_ids": node_ids[:12],
        "knowledge_base": knowledge_base,
        "kinds": list(KINDS),
    }
