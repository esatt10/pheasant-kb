"""One canonical entity as the caller may see it: the entity card.

`graph.entity_registry` links every ``entity`` mention to a
``canonical_entity`` node by a ``refers_to`` edge. A card is that node read
back through the caller: the mentions that refer to it, the documents that
mention those, the spellings and sources they come from.

Everything on a card is derived from what the caller may read. A mention
counts only when at least one document the caller may read (and that this
knowledge base owns) mentions it, and the label, aliases and sources are read
off those mentions alone, so a spelling that appears only in a withheld
document does not leak through the card. An entity with no such mention is
**404**, never 403: "it exists and you may not see it" names it.

Found by id (the canonical node's, or any mention's, which is followed to its
canonical entity) or by name, which is resolved with the registry's own rules
(`entity_registry.resolve`), so ``The Terraform`` finds ``Terraform``.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from pheasant.graph import entity_registry
from pheasant.graph.provenance import REFERS_TO
from pheasant.services import ServiceContext, kb_scope
from pheasant.services.errors import EntityNotFound, InvalidRequest
from pheasant.services.inventory_detail import (
    _artifacts,
    _has_in_edges,
    _incoming,
    _node_attributes,
    _outgoing,
    _rows_for,
    _short,
)
from pheasant.services.visibility import catching_up

#: Documents and aliases a card lists of each; ``total`` says how many there are.
MAX_CARD_ITEMS = 50


def card(
    context: ServiceContext,
    *,
    entity_id: str | None = None,
    name: str | None = None,
    knowledge_base: str | None = None,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
) -> dict[str, Any]:
    """The entity card for ``entity_id`` or ``name``, filtered by the caller."""

    kb_id = context.knowledge_base(knowledge_base)
    wanted = str(entity_id or "").strip()
    asked = str(name or "").strip()
    if not wanted and not asked:
        raise InvalidRequest("give an entity id or a name")
    graph = context.graph
    if graph is None:
        raise EntityNotFound(wanted or asked)
    target = _canonical(context, graph, wanted, asked)
    if target is None:
        raise EntityNotFound(wanted or asked)
    mentions = [
        src for src, tgt, types in _incoming(graph, [target], everyone=[]) if REFERS_TO in types
    ]
    if not mentions:
        raise EntityNotFound(wanted or asked)
    if _has_in_edges(graph):
        into = list(_incoming(graph, sorted(set(mentions)), everyone=[]))
    else:
        everyone = [str(r["id"]) for r in _artifacts(context, principal, principal_groups)]
        into = list(_incoming(graph, sorted(set(mentions)), everyone=everyone))
    named_by: dict[str, set[str]] = {}
    for src, tgt, types in into:
        if "mentions" in types:
            named_by.setdefault(tgt, set()).add(src)
    readable = _rows_for(
        context,
        sorted({doc for docs in named_by.values() for doc in docs}),
        principal,
        principal_groups,
    )
    configured = context.config.knowledge_base_id
    readable = {
        doc: row
        for doc, row in readable.items()
        if kb_scope.owner_of(str(row["source_id"]), configured) == kb_id
    }
    visible = {mention for mention, docs in named_by.items() if docs & readable.keys()}
    # A regional entity can be public even when the requested spelling occurs
    # only in a private document. Do not confirm that mention's identity.
    if not visible or (wanted in mentions and wanted not in visible):
        raise EntityNotFound(wanted or asked)
    attrs = _node_attributes(graph, sorted(visible))
    labels = Counter(
        entity_registry.display_label(str(node.get("label")))
        for node in attrs.values()
        if node and node.get("label")
    )
    documents = sorted(
        {doc for mention in visible for doc in named_by[mention] if doc in readable},
        key=lambda doc: (str(readable[doc]["source_id"]), str(readable[doc]["relative_path"])),
    )
    sources = Counter(str(readable[doc]["source_id"]) for doc in documents)
    pending = catching_up(context, sources)
    settled = [doc for doc in documents if readable[doc]["source_id"] not in pending]
    aliases = sorted(labels, key=lambda label: (-labels[label], entity_registry.label_rank(label)))
    overlay_count = 0
    if context.state is not None:
        try:
            ov_rows = context.state.rows(
                "SELECT mention_id FROM pilot_entity_assignments WHERE kb_id=? AND target_id=?",
                (kb_id, target),
            )
            overlay_count = len(ov_rows)
        except Exception:  # noqa: BLE001 - overlay table absent before first edit
            overlay_count = 0
    return {
        "knowledge_base": kb_id,
        "entity": {
            "id": target,
            "label": entity_registry.best_label(labels) or target,
            "aliases": {"items": aliases[:MAX_CARD_ITEMS], "total": len(aliases)},
            "mentions": len(visible),
            "sources": [{"source": s, "documents": n} for s, n in sorted(sources.items())],
            "catching_up": pending,
            "type": _visible_type(attrs),
            "related": _related(graph, target, settled),
            "overlay_assignments": overlay_count,
        },
        "documents": {
            "items": [_short(readable[doc]) for doc in documents[:MAX_CARD_ITEMS]],
            "total": len(documents),
        },
    }


def _visible_type(attrs: dict[str, Any]) -> str:
    """Classify from visible mentions only, without regional seed metadata."""
    signals = {
        match.signal
        for node in attrs.values()
        if node and (match := entity_registry.resolve(str(node.get("label") or ""), node))
    }
    for signal, label in (("company_id", "company"), ("email", "email"), ("domain", "domain")):
        if signal in signals:
            return label
    return "name"


def _related(graph: Any, target: str, documents: list[str]) -> list[dict[str, Any]]:
    """Rank by distinct readable co-mentions. Never read a global alias or degree."""
    if not documents:
        return []
    support: dict[str, set[str]] = {}
    for doc, mention, types in _outgoing(graph, documents):
        if "mentions" in types:
            support.setdefault(mention, set()).add(doc)
    if not support:
        return []
    attrs = _node_attributes(graph, sorted(support))
    docs: dict[str, set[str]] = {}
    labels: dict[str, Counter[str]] = {}
    for mention, other, types in _outgoing(graph, sorted(support)):
        if other == target or REFERS_TO not in types:
            continue
        label = (attrs.get(mention) or {}).get("label")
        if not label:
            continue
        docs.setdefault(other, set()).update(support[mention])
        labels.setdefault(other, Counter())[entity_registry.display_label(str(label))] += 1
    ranked = sorted(docs, key=lambda key: (-len(docs[key]), key))
    return [
        {"id": key, "label": entity_registry.best_label(labels[key]), "documents": len(docs[key])}
        for key in ranked[:5]
    ]


def _canonical(context: ServiceContext, graph: Any, wanted: str, asked: str) -> str | None:
    """The canonical entity an id or a name addresses, if the graph holds one."""

    if wanted:
        node = _node_attributes(graph, [wanted]).get(wanted)
        if not node:
            return None
        if node.get("type") == entity_registry.CANONICAL_TYPE:
            return wanted
        if node.get("type") != entity_registry.MENTION_TYPE:
            return None
        for _src, tgt, types in _outgoing(graph, [wanted]):
            if REFERS_TO in types:
                return tgt
        # A mention its source has not linked yet (the registry links a
        # source on its next full sync) still opens the entity of its name.
        asked = str(node.get("label") or "").strip()
        if not asked:
            return None
    configured = context.config.knowledge_base_id
    seeds = entity_registry.seeds_for(context.state, configured)
    match = entity_registry.resolve(asked, {}, seeds)
    if match is None:
        return None
    target = entity_registry.canonical_id(configured, match.key)
    node = _node_attributes(graph, [target]).get(target)
    return target if node and node.get("type") == entity_registry.CANONICAL_TYPE else None
