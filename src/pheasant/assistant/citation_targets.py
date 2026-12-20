from __future__ import annotations

from typing import Any


def locate(citation: dict[str, Any]) -> dict[str, Any]:
    source = citation.get("source_id")
    if not source or citation.get("memory"):
        return citation
    prefix = f"chunk:{source}:"
    node = str(citation.get("node_id") or "")
    if not citation.get("chunk_id") and node.startswith(prefix) and ":sha256=" in node:
        citation["chunk_id"] = node
    chunk = str(citation.get("chunk_id") or "")
    if not citation.get("relative_path") and chunk.startswith(prefix) and ":sha256=" in chunk:
        citation["relative_path"] = chunk[len(prefix) :].rsplit(":sha256=", 1)[0]
    return citation


def locate_all(payload: dict[str, Any]) -> dict[str, Any]:
    for citation in payload.get("citations") or []:
        if isinstance(citation, dict):
            locate(citation)
    return payload
