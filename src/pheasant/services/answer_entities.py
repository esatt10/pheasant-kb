"""The entities an answer names, so the reader can open each one's card.

An answer's ``entities`` lists the canonical entities (`graph.entity_registry`)
that a document the answer cited mentions *and* whose name the answer's text
uses, in the order the text first uses them. Each carries the spelling as it
appears in the text, which is what the UI turns into a chip, and the id that
`GET /entities` and MCP `get_entity` open.

Read from the cited documents' own mentions, never from the canonical node's
label: that label is the best spelling across every document, a withheld one
included, and the citations are already what the caller may read. Best
effort, like ``freshness``: an answer never fails for its chips.
"""

from __future__ import annotations

import re
from typing import Any

from pheasant.graph import entity_registry
from pheasant.graph.provenance import REFERS_TO
from pheasant.services import ServiceContext
from pheasant.services.inventory_detail import _node_attributes, _outgoing

#: Chips one answer carries; the text rarely names more worth opening.
MAX_ENTITIES = 12
#: A name shorter than this matches inside too many words to be worth a chip.
MIN_NAME = 3


def named(context: ServiceContext, payload: dict[str, Any]) -> list[dict[str, str]]:
    """``[{id, label, text}]`` for the entities the answer's text names."""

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
            # The registry's spelling first ("Kestrel Gateway", not "The ...").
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
                continue  # "token", "use Key Vault references": words, not a name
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
    """Drop a name whose first use sits inside a longer one's: "Azure" and
    "Service" are not chips of their own where the text says "Azure Container
    Apps" and "App Service"."""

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
    # Sentence-initial pronouns are often extracted as title-case names.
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
    """The artifact ids the citations name, read off their source and path."""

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
