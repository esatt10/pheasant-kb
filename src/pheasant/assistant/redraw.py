from __future__ import annotations


def redraw_handle(request: str, citations: list[dict], knowledge_base: str | None) -> dict:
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
