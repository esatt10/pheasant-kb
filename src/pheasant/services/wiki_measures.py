from __future__ import annotations

import json
import math
from typing import Any

from pheasant.persistence import spend_book
from pheasant.persistence import wiki_tables as tables
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, wiki, wiki_settings, wiki_upkeep

TARGETS = {"backed_share": 0.95, "update_seconds_p95": 300}


def _p95(values: list[float]) -> float | None:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)] if ordered else None


def _dollars(used: dict[str, dict[str, int]], key: str) -> float:
    return round(used.get(key, {}).get("spent", 0) / 1_000_000, 4)


def measures(context: ServiceContext) -> dict[str, Any]:
    require_permission("artifacts.manage")
    kb_id = wiki._open(context)
    if not wiki_upkeep.visible(context, kb_id):
        return {"knowledge_base": kb_id, "enabled": False}
    settings = wiki_settings.current(context)
    pages = context.state.rows(
        "SELECT a.payload_json AS payload FROM wiki_pages p JOIN saved_artifacts a "
        "ON a.id = p.artifact_id WHERE p.kb_id=? AND p.state IN (?,?)",
        (kb_id, tables.PUBLISHED, tables.HELD),
    )
    counts = {"total": 0, "backed": 0}
    for row in pages:
        support = (json.loads(row["payload"]).get("draft") or {}).get("support") or {}
        for name in counts:
            counts[name] += int(support.get(name) or 0)
    work = tables.work(context.state, kb_id)
    recent = [float(one) for one in work["progress"].get("recent") or []]
    month = wiki_upkeep.month_bucket(context, settings.monthly_limit).key
    first = wiki_upkeep.first_bucket(kb_id, settings.first_build_limit).key
    used = spend_book.used(context.state, [month, first])
    share = counts["backed"] / counts["total"] if counts["total"] else None
    return {
        "knowledge_base": kb_id,
        "enabled": True,
        "pages": len(pages),
        "sentences": counts["total"],
        "backed_share": round(share, 4) if share is not None else None,
        "page_bytes": sum(len(row["payload"]) for row in pages),
        "updates": len(recent),
        "update_seconds_p95": _p95(recent),
        "first_build_spent": _dollars(used, first),
        "first_build_limit": settings.first_build_limit,
        "month_spent": _dollars(used, month),
        "monthly_limit": settings.monthly_limit,
        "targets": TARGETS,
    }
