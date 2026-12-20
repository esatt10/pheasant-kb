from __future__ import annotations

import re
from typing import Any

from pheasant.graph import entity_registry
from pheasant.graph.provenance import REFERS_TO
from pheasant.services import ServiceContext
from pheasant.services.inventory_detail import _node_attributes, _outgoing

MAX_ENTITIES = 12
MIN_NAME = 3


def named(context: ServiceContext, payload: dict[str, Any]) -> list[dict[str, str]]:
    text = str(payload.get("answer") or "")
    graph = context.graph
    if not text.strip() or graph is None:
        return []
    try:
        documents = _cited_documents(context, payload.get("citations") or [])
        if not documents:
            return []
        mentions = sorted(
            {tgt for _src, tgt, types in _outgoing(graph, documents) if "mentions" in types}
        )
        canonical: dict[str, str] = {}
        for src, tgt, types in _outgoing(graph, mentions):
            if REFERS_TO in types:
                canonical[src] = tgt
        labels = _node_attributes(graph, sorted(canonical))
        found: dict[str, tuple[int, str]] = {}
        for mention, target in canonical.items():
            raw = str((labels.get(mention) or {}).get("label") or "").strip()
            spellings = dict.fromkeys((entity_registry.display_label(raw), raw))
            hit = next(
                ((at, label) for label in spellings if (at := _first_use(text, label)) is not None),
                None,
            )
            if hit is None:
                continue
            at, label = hit
            spelled = text[at : at + len(label)]
            if not any(ch.isupper() for ch in spelled) or not (
                spelled[0].isupper() or spelled[0].isdigit()
            ):
                continue
            if target not in found or at < found[target][0]:
                found[target] = (at, spelled)
    except Exception:  # noqa: BLE001 - chips are a convenience; the answer stands
        return []
    ordered = _outermost(sorted(found.items(), key=lambda item: item[1][0]))[:MAX_ENTITIES]
    return [
        {"id": target, "label": entity_registry.display_label(spelled), "text": spelled}
        for target, (_at, spelled) in ordered
    ]


def _outermost(found: list[tuple[str, tuple[int, str]]]) -> list[tuple[str, tuple[int, str]]]:
    spans = [(at, at + len(spelled)) for _target, (at, spelled) in found]
    kept = []
    for index, item in enumerate(found):
        start, end = spans[index]
        inside = any(
            other != index and s <= start and end <= e and (e - s) > (end - start)
            for other, (s, e) in enumerate(spans)
        )
        if not inside:
            kept.append(item)
    return kept


def _first_use(text: str, label: str) -> int | None:
    if label.casefold() in {
        "nothing",
        "something",
        "anything",
        "everything",
        "someone",
        "everyone",
        "anyone",
        "nobody",
        "these",
        "those",
        "there",
    }:
        return None
    if len(label) < MIN_NAME:
        return None
    match = re.search(rf"(?<![\w-]){re.escape(label)}(?![\w-])", text, re.IGNORECASE)
    return match.start() if match else None


def _cited_documents(context: ServiceContext, citations: list[dict[str, Any]]) -> list[str]:
    pairs = {
        (str(c.get("source_id") or c.get("source")), str(c.get("relative_path")))
        for c in citations
        if (c.get("source_id") or c.get("source")) and c.get("relative_path")
    }
    found: set[str] = set()
    chunk = sorted(pairs)
    for start in range(0, len(chunk), 100):
        part = chunk[start : start + 100]
        clause = " OR ".join("(source_id = ? AND relative_path = ?)" for _ in part)
        params = [value for pair in part for value in pair]
        for row in context.state.rows(f"SELECT id FROM artifacts WHERE {clause}", tuple(params)):
            found.add(str(row["id"]))
    return sorted(found)
