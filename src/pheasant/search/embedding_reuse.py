from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pheasant.telemetry.metrics import REGISTRY

LOOKUP_BATCH = 500
DONORS_PER_HASH = 4

Donors = Callable[[list[str]], dict[str, list[str]]]

REUSED_METRIC = "pheasant_embeddings_reused_total"
REGISTRY.counter(REUSED_METRIC, "Chunks stored with a vector reused from equal text, not embedded.")


def record_reused(count: int) -> None:
    if count > 0:
        REGISTRY.inc(REUSED_METRIC, float(count))


def chunk_donors(state: Any) -> Donors:
    def donors(hashes: list[str]) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        unique = sorted({h for h in hashes if h})
        for start in range(0, len(unique), LOOKUP_BATCH):
            batch = unique[start : start + LOOKUP_BATCH]
            clause, params = state.dialect.in_clause("text_hash", batch)
            sql = f"SELECT text_hash, id FROM chunks WHERE {clause}"
            for row in state.rows(sql, tuple(params)):
                ids = found.setdefault(str(row["text_hash"]), [])
                if len(ids) < DONORS_PER_HASH:
                    ids.append(str(row["id"]))
        return found

    return donors


def reusable_vectors(
    store: Any, donors: Donors, pending: list[dict[str, Any]]
) -> dict[str, list[float]]:
    vectors_for = getattr(store, "vectors_for", None)
    if vectors_for is None or not pending:
        return {}
    try:
        pending_ids = {str(chunk["id"]) for chunk in pending}
        candidates = donors([str(chunk.get("text_hash") or "") for chunk in pending])
        wanted = sorted(
            {cid for ids in candidates.values() for cid in ids if cid not in pending_ids}
        )
        if not wanted:
            return {}
        stored = vectors_for(wanted)
    except Exception:  # noqa: BLE001 - an optimisation, never a sync failure
        import logging

        logging.getLogger(__name__).warning("Embedding reuse lookup failed", exc_info=True)
        return {}
    reused: dict[str, list[float]] = {}
    for chunk in pending:
        for donor in candidates.get(str(chunk.get("text_hash") or ""), ()):
            if donor in stored:
                reused[str(chunk["id"])] = stored[donor]
                break
    return reused
