from __future__ import annotations

import logging
from typing import Any

from pheasant.assistant.inventory import InventoryQuestion

logger = logging.getLogger(__name__)
ONE_ONLY = frozenset({"help", "taxonomy"})
TOTALLED = frozenset({"overview", "sources", "counts", "types", "sync"})
MOST = 50


def bases(asked: InventoryQuestion, search: Any) -> tuple[str, ...]:
    across = tuple(getattr(getattr(search, "union", None), "native", ()))
    return across[:MOST] if len(across) > 1 and asked.action not in ONE_ONLY else ()


def _empty(result: dict[str, Any]) -> bool:
    return bool(result.get("error")) or result.get("total") == 0


def answer(
    asked: InventoryQuestion, context: Any, names: tuple[str, ...], *, max_items: int, **who: Any
) -> tuple[str, dict[str, Any]]:
    from pheasant.assistant import inventory_answer
    from pheasant.services import kb_scope
    from pheasant.services.errors import ServiceError

    called = {
        str(row["id"]): str(row["name"] or row["id"])
        for row in context.state.rows("SELECT id, name FROM knowledge_bases")
    }
    called[context.config.knowledge_base_id] = context.config.knowledge_base_name
    found: list[tuple[str, dict[str, Any]]] = []
    refused: ServiceError | None = None
    for kb_id in names:
        try:
            with kb_scope.bound(kb_id), kb_scope.unscoped_across():
                one = inventory_answer.lookup(asked, context, max_items=max_items, **who)
        except ServiceError as failure:
            refused = failure
            continue
        found.append((kb_id, one))
    if not found:
        raise refused or LookupError("no knowledge base answered")
    told = [one for one in found if not _empty(one[1]["result"])] or found[:1]
    parts = []
    if asked.action in TOTALLED:
        parts.append(_total([one["result"] for _, one in found]))
    for kb_id, one in told:
        shown = {**one, "page": None}
        body = inventory_answer.body(asked, shown, max_items=max_items)
        parts.append(f"### {called.get(kb_id, kb_id)}\n\n{body}")
    text = "\n\n".join(parts) + "\n\n" + inventory_answer.footer(asked, found[0][1]["tool"])
    listed = [{"id": kb_id, "name": called.get(kb_id, kb_id), **one} for kb_id, one in told]
    return text, {"tool": found[0][1]["tool"], "result": {"knowledge_bases": listed}}


def _total(results: list[dict[str, Any]]) -> str:
    documents = sources = 0
    for result in results:
        totals = result.get("totals") or {}
        documents += int(totals.get("documents") or result.get("total") or 0)
        sources += int(totals.get("sources") or 0)
    counted = f"**{documents:,} document{'' if documents == 1 else 's'}**"
    if sources:
        counted += f" from {sources:,} source{'' if sources == 1 else 's'}"
    return f"{counted} in {len(results)} knowledge bases."
