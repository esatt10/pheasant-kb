"""How long a change takes to become searchable, by stage and by source.

The operation behind ``GET /indexing/timings`` and MCP
``get_indexing_timings``. Every document a sync commits leaves one row in
``document_timings`` (`sync/doc_timing.py`); this reads them back as
p50/p95/p99 per stage -- queued, waiting for a lane, preparing, committing,
embedding until searchable, and the whole interval -- for the knowledge base
and for each of its sources, plus the latest documents with their own times.

A pooled knowledge base sees only its own sources, by the same rule every
listing uses (`services/kb_scope.py`). Read-only, and on the request path only
as one indexed range read.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.persistence import document_timings as store
from pheasant.registry.kb_names import owner_of
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest

MAX_HOURS = 24 * store.RETENTION_DAYS
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _sources(context: ServiceContext, kb_id: str, region_kb: str, since: str) -> list[str] | None:
    """The sources ``kb_id`` may see, or ``None`` when nothing needs filtering."""

    from pheasant.services.kb_scope import foreign_sources

    if kb_id == region_kb and not foreign_sources(context.state, region_kb):
        return None
    rows = context.state.rows(
        "SELECT DISTINCT source_id FROM document_timings WHERE kb_id = ? AND committed_at >= ?",
        (region_kb, since),
    )
    return [
        str(row["source_id"]) for row in rows if owner_of(str(row["source_id"]), region_kb) == kb_id
    ]


def indexing_timings(
    context: ServiceContext,
    knowledge_base: str | None = None,
    *,
    hours: float = 24.0,
    source: str | None = None,
    recent: int = 20,
) -> dict[str, Any]:
    """Stage percentiles for the knowledge base and per source, and recent documents."""

    try:
        hours = float(hours)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest("hours must be a number") from exc
    if not 0 < hours <= MAX_HOURS:
        raise InvalidRequest(f"hours must be between 0 and {MAX_HOURS}")
    kb_id = context.knowledge_base(knowledge_base)
    region_kb = str(context.config.knowledge_base_id)
    since = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
    allowed = _sources(context, kb_id, region_kb, since)
    if source:
        if allowed is not None and source not in allowed:
            allowed = []
        else:
            allowed = [source]
    payload = store.summary(context.state, region_kb, hours=hours, sources=allowed)
    payload["knowledge_base"] = kb_id
    payload["recent"] = (
        store.recent(context.state, region_kb, limit=int(recent), sources=allowed)
        if int(recent or 0) > 0
        else []
    )
    payload["stage_order"] = list(store.STAGES)
    payload["note"] = (
        "Each committed document's time from the change being seen (or queued) "
        "to being searchable by every arm. visible_ms ends when the sync's "
        "vectors were flushed and its graph finalized."
    )
    return payload


def freshness(context: ServiceContext, citations: list[dict[str, Any]]) -> dict[str, Any] | None:
    """When the newest cited document became searchable: the answer's freshness.

    From the timing rows where a document has one, else its artifact row's
    ``last_indexed_at``; the passages the answer used first, every cited one
    when none of those is indexed. Evidence that is in no index yet (a page
    read live from the web) is counted as ``live`` with no time. ``None``
    only when nothing was cited, which the trust line already calls a gap.
    """

    citations = list(citations or [])
    if not citations:
        return None
    used = [c for c in citations if c.get("used") is not False]
    found = _visible(context, used) or _visible(context, citations)
    if not found:
        live = sum(1 for c in citations if c.get("web") or _is_url(c.get("relative_path")))
        return {
            "newest_visible_at": None,
            "newest_source": None,
            "newest_path": None,
            "oldest_visible_at": None,
            "documents": 0,
            "live": live,
        }
    (source, path), newest = max(found.items(), key=lambda item: store.parse(item[1]) or _EPOCH)
    oldest = min(found.values(), key=lambda value: store.parse(value) or _EPOCH)
    return {
        "newest_visible_at": newest,
        "newest_source": source,
        "newest_path": path,
        "oldest_visible_at": oldest,
        "documents": len(found),
    }


def _is_url(value: Any) -> bool:
    return str(value or "").startswith(("http://", "https://"))


def _visible(context: ServiceContext, citations: list[dict[str, Any]]) -> dict[tuple, str]:
    pairs = set()
    for citation in citations:
        source = citation.get("source_id") or citation.get("source")
        path = citation.get("relative_path")
        if source and path:
            pairs.add((str(source), str(path)))
    if not pairs:
        return {}
    region_kb = str(context.config.knowledge_base_id)
    try:
        found = store.visible_at_for(context.state, region_kb, list(pairs))
        missing = [pair for pair in pairs if pair not in found]
        for start in range(0, len(missing), 100):
            chunk = missing[start : start + 100]
            clause = " OR ".join("(source_id = ? AND relative_path = ?)" for _ in chunk)
            params: list[Any] = []
            for pair in chunk:
                params.extend(pair)
            for row in context.state.rows(
                f"SELECT source_id, relative_path, last_indexed_at FROM artifacts WHERE {clause}",
                tuple(params),
            ):
                if row["last_indexed_at"]:
                    found[(row["source_id"], row["relative_path"])] = str(row["last_indexed_at"])
    except Exception:  # noqa: BLE001 - freshness is a label; an answer never fails for it
        return {}
    return found
