from __future__ import annotations

from typing import Any

MAX_FIGURES = 8
SUMMARY_CHARS = 180
CAPTION_CHARS = 400


def tidy_caption(text: str, *, truncated: bool = False, limit: int = CAPTION_CHARS) -> str:
    text = " ".join(str(text or "").split())
    if not text or (len(text) <= limit and not truncated):
        return text
    cut = text[:limit]
    boundary = max(cut.rfind(". "), cut.rfind("; "))
    if boundary >= len(cut) * 0.5:
        return cut[: boundary + 1].rstrip(";") + " …"
    space = cut.rfind(" ")
    return (cut[:space] if space > 0 else cut).rstrip(" ,;:") + " …"


def with_full_captions(state: Any, figures: list[dict]) -> list[dict]:
    if state is None or not figures:
        return figures
    ids = [str(f["node_id"]) for f in figures if f.get("node_id")]
    if not ids:
        return figures
    try:
        rows = state.rows(
            "SELECT artifact_id, text FROM chunks WHERE chunk_index=0 AND artifact_id IN ("
            + ",".join("?" for _ in ids)
            + ")",
            tuple(ids),
        )
    except Exception:  # pragma: no cover - a caption is never load-bearing
        return figures
    texts = {str(row["artifact_id"]): str(row["text"] or "") for row in rows}
    for figure in figures:
        text = texts.get(str(figure.get("node_id")))
        if text and text.strip():
            figure["caption"] = tidy_caption(text)
    return figures


def collect_figures(graph: Any, node_ids: list[str], limit: int = MAX_FIGURES) -> list[dict]:
    if graph is None or not node_ids:
        return []
    remote = getattr(graph, "remote_figures", None)
    if callable(remote):
        return list(remote(node_ids=node_ids, limit=limit) or [])

    def attrs_of(node_id: str) -> dict[str, Any] | None:
        try:
            return dict(graph.nodes[node_id])
        except (KeyError, AttributeError, TypeError):
            return None

    def caption_of(image_id: str) -> str:
        for _source, target, edge_map in graph.out_edges(image_id):
            if any(data.get("type") == "has_chunk" for data in edge_map.values()):
                chunk = attrs_of(target) or {}
                if chunk.get("summary"):
                    summary = str(chunk["summary"])
                    return tidy_caption(summary, truncated=len(summary) >= SUMMARY_CHARS)
        return ""

    figures: dict[str, dict[str, Any]] = {}

    def add(image_id: str, image: dict[str, Any], via: str | None, alt: str | None) -> None:
        entry = figures.get(image_id)
        if entry is None:
            entry = figures[image_id] = {
                "node_id": image_id,
                "relative_path": image.get("relative_path"),
                "source_id": image.get("source_id"),
                "caption": caption_of(image_id),
                "alt": "",
                "embedded_in": [],
            }
        if via and via not in entry["embedded_in"]:
            entry["embedded_in"].append(via)
        if alt and not entry["alt"]:
            entry["alt"] = str(alt)

    for node_id in node_ids:
        if len(figures) >= limit:
            break
        if node_id not in graph:
            continue
        own = attrs_of(node_id) or {}
        if own.get("type") == "image":
            add(node_id, own, None, None)
            continue
        for _source, target, edge_map in graph.out_edges(node_id):
            for data in edge_map.values():
                if data.get("type") != "embeds":
                    continue
                image = attrs_of(target)
                if image and image.get("type") == "image":
                    add(target, image, node_id, data.get("alt"))
    return list(figures.values())[:limit]
