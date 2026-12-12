"""Closing knowledge gaps: re-ask after the corpus changes, close only on evidence.

A gap is closed by a document, never by a judgement. After a sync that changed
something, each working gap's question is asked again as its latest asker
(their principal, so a document they cannot read cannot close it for them),
and the gap closes when a document that holds enough of its words
(``memory.gaps.close_coverage``) answers, and that document was not already
there when the gap was diagnosed (``seen_paths``: a document that held the
words and was still not used is the weak answer, not its fix). The closing
document is named on the gap.

An untouched corpus re-asks nothing: the post-sync hook runs only when a sync
indexed or removed something, and asks at most ``recheck_cap`` gaps, the ones
asked most first. A person can ask one again at any time
(:func:`recheck` with ``gap_ids``).
"""

from __future__ import annotations

import logging
from typing import Any

from pheasant.artifacts import gaps as domain
from pheasant.persistence import gap_store

logger = logging.getLogger(__name__)


def _ordered(config: Any, state: Any, kb_id: str, candidates: list[dict]) -> list[dict]:
    window = gap_store.demand(state, kb_id, domain._window_start(config, domain.utc_now()))
    return sorted(
        candidates,
        key=lambda gap: (-int((window.get(gap["id"]) or {}).get("asks") or 0), gap["id"]),
    )


def recheck(
    config: Any,
    state: Any,
    kb_id: str,
    searcher: Any,
    *,
    gap_ids: list[str] | None = None,
    source: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """Ask gaps again; close each one a new document now answers.

    ``source`` limits the closing evidence to documents of the source a sync
    just changed. ``gap_ids`` names the gaps; otherwise every working gap, at
    most ``recheck_cap`` of them.
    """

    cap = max(0, int(domain.settings(config).recheck_cap))
    if gap_ids is not None:
        candidates = [g for g in (gap_store.get(state, kb_id, i) for i in gap_ids) if g]
    else:
        candidates = _ordered(
            config, state, kb_id, gap_store.listing(state, kb_id, list(domain.WORKING))
        )[:cap]
    checked: list[dict[str, Any]] = []
    for gap in candidates:
        try:
            checked.append(_one(config, state, kb_id, searcher, gap, source=source, actor=actor))
        except Exception:  # noqa: BLE001 - one gap's search failing leaves the rest
            logger.warning("could not ask gap %s again", gap["id"], exc_info=True)
            checked.append({"id": gap["id"], "closed": False, "error": "search failed"})
    return {
        "checked": len(checked),
        "closed": sum(1 for item in checked if item.get("closed")),
        "gaps": checked,
    }


def _one(
    config: Any,
    state: Any,
    kb_id: str,
    searcher: Any,
    gap: dict[str, Any],
    *,
    source: str | None,
    actor: str | None,
) -> dict[str, Any]:
    now = domain.iso(domain.utc_now())
    acl = bool(getattr(config.security, "acl_enforced", False))
    hits = domain.search_hits(
        config,
        searcher,
        kb_id,
        gap["question"],
        principal=domain.latest_asker(state, gap["id"]),
        as_asker=acl,
        source_name=source,
    )
    seen = set(gap.get("seen_paths") or [])
    found = [
        (hit, share)
        for hit, share in domain.covering(config, state, gap, hits)
        if domain.document_key(domain.hit_document(hit)) not in seen
    ]
    fields: dict[str, Any] = {
        "recheck_count": int(gap.get("recheck_count") or 0) + 1,
        "last_rechecked_at": now,
        "updated_at": now,
    }
    if gap["status"] not in domain.WORKING or not found:
        gap_store.update(state, kb_id, gap["id"], **fields)
        domain.record(
            state, kb_id, gap["id"], "rechecked", actor=actor, detail={"closed": False}, at=now
        )
        return {"id": gap["id"], "closed": False, "status": gap["status"]}
    hit, share = max(found, key=lambda pair: pair[1])
    document = domain.hit_document(hit)
    resolution = {**document, "coverage": round(share, 2), "closed_at": now, "by": "re-ask"}
    fields.update(status="closed", resolution=resolution)
    gap_store.update(state, kb_id, gap["id"], **fields)
    domain.record(
        state,
        kb_id,
        gap["id"],
        "closed",
        actor=actor,
        detail={"document": document, "coverage": round(share, 2)},
        at=now,
    )
    return {"id": gap["id"], "closed": True, "status": "closed", "document": document}


def after_sync(engine: Any, source_name: str, mode: str, result: Any) -> None:
    """The post-sync hook (`sync.post_sync`): re-ask when a sync changed something."""

    config = engine.config
    if not domain.enabled(config) or source_name.startswith("__"):
        return
    details = getattr(result, "details", None) or {}
    changed = int(getattr(result, "indexed_artifacts", 0) or 0) + int(
        details.get("removed_artifacts") or 0
    )
    if changed <= 0 or str(getattr(result, "status", "")) in {"failed", "cancelled", "skipped"}:
        return
    searcher = engine.region_searcher()
    outcome = recheck(
        config,
        engine.state,
        config.knowledge_base_id,
        searcher,
        source=source_name,
        actor=f"sync:{source_name}",
    )
    if outcome["checked"]:
        logger.info(
            "knowledge gaps: asked %d again after syncing %s, closed %d",
            outcome["checked"],
            source_name,
            outcome["closed"],
        )
