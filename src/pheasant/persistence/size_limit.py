from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

BYTES_PER_GB = 1024**3
GROWING_MODES = frozenset({"incremental", "full"})


def limit_gb(config: Any) -> float | None:
    value = getattr(getattr(config, "storage", None), "knowledge_base_limit_gb", None)
    try:
        number = float(value) if value is not None else 0.0
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def indexed_bytes(state: Any) -> int:
    try:
        rows = state.rows("SELECT COALESCE(SUM(size_bytes), 0) FROM artifacts")
        return int(next(iter(dict(rows[0]).values())) or 0) if rows else 0
    except Exception:  # noqa: BLE001 - a fresh region has no tables yet
        return 0


def pooled_limit_gb(config: Any) -> float | None:
    value = getattr(getattr(config, "knowledge_bases", None), "pooled_limit_gb", None)
    try:
        number = float(value) if value is not None else 0.0
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def kb_bytes(state: Any, kb_id: str) -> int:
    try:
        rows = state.rows(
            "SELECT COALESCE(SUM(a.size_bytes), 0) FROM artifacts a "
            "JOIN sources s ON s.id=a.source_id WHERE s.knowledge_base_id=?",
            (kb_id,),
        )
        return int(next(iter(dict(rows[0]).values())) or 0) if rows else 0
    except Exception:  # noqa: BLE001 - a fresh region has no tables yet
        return 0


def describe(config: Any, state: Any, *, indexed: int | None = None) -> dict[str, Any]:
    limit = limit_gb(config)
    held = indexed_bytes(state) if indexed is None else int(indexed)
    return {
        "indexed_bytes": held,
        "limit_gb": limit,
        "limit_used": round(held / (limit * BYTES_PER_GB), 4) if limit else None,
        "full": bool(limit) and held >= limit * BYTES_PER_GB,
    }


def reached(config: Any, state: Any, kb_id: str | None = None) -> dict[str, Any] | None:
    limit = limit_gb(config)
    if limit is not None:
        held = indexed_bytes(state)
        if held >= limit * BYTES_PER_GB:
            return {"reason": "knowledge base full", "indexed_bytes": held, "limit_gb": limit}
    pooled = pooled_limit_gb(config)
    if pooled is None or not kb_id or kb_id == getattr(config, "knowledge_base_id", None):
        return None
    held = kb_bytes(state, kb_id)
    if held < pooled * BYTES_PER_GB:
        return None
    return {
        "reason": "knowledge base full",
        "indexed_bytes": held,
        "limit_gb": pooled,
        "knowledge_base": kb_id,
    }


def blocks(
    config: Any, state: Any, mode: str, source_name: str = "", kb_id: str | None = None
) -> dict[str, Any] | None:
    if mode not in GROWING_MODES:
        return None
    full = reached(config, state, kb_id)
    if full is not None:
        logger.warning(
            "%s: sync skipped, the knowledge base holds %.2f GB of its %.2f GB limit",
            source_name or "source",
            full["indexed_bytes"] / BYTES_PER_GB,
            full["limit_gb"],
        )
    return full
