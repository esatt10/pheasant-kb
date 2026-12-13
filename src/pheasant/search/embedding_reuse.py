"""Embed a text once: a chunk whose exact text is already embedded reuses the vector.

A chunk id carries its source and path as well as its ``text_hash``, so store
membership -- what keeps an unchanged chunk from reaching the embedder -- says
nothing about the *same text* under another id. A renamed folder, a
re-uploaded file, the same repository registered in a second pooled knowledge
base, or a page web research kept twice each embedded every chunk again: a
model call, and its cost, for a vector the store already held.

Two facts make reuse exact rather than a cache to invalidate:

* the embedder is called with the chunk's text and nothing else
  (:meth:`~pheasant.search.vector_indexer.VectorIndexer._embed_and_store`),
  so equal ``text_hash`` means equal input; and
* the vector store holds one embedding space at a time -- switching the
  model re-embeds every stored chunk under the ``__embeddings__`` lease before
  a sync writes a vector (:mod:`pheasant.search.embedding_selection`) -- so a
  stored vector is already in the space the new chunk needs.

The donors are found in ``chunks`` (``text_hash`` is a column of every row,
indexed by :func:`pheasant.persistence.derived_indexes.migrate_derived_indexes`)
and their vectors read from the store; a donor whose vector is not stored yet
simply donates nothing. ``search.embeddings.reuse_vectors: false`` turns it off.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pheasant.telemetry.metrics import REGISTRY

#: Donor lookups are batched like the store's own deletes.
LOOKUP_BATCH = 500
#: Candidates read per hash: one stored vector is enough, a few cover the case
#: where the first ids found have not been embedded yet.
DONORS_PER_HASH = 4

Donors = Callable[[list[str]], dict[str, list[str]]]

REUSED_METRIC = "pheasant_embeddings_reused_total"
REGISTRY.counter(REUSED_METRIC, "Chunks stored with a vector reused from equal text, not embedded.")


def record_reused(count: int) -> None:
    """Count chunks that cost no embedding call (exported on ``/metrics``)."""

    if count > 0:
        REGISTRY.inc(REUSED_METRIC, float(count))


def chunk_donors(state: Any) -> Donors:
    """``text_hash -> [chunk ids]`` for the hashes asked about, from ``chunks``."""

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
    """``chunk id -> stored vector`` for every pending chunk whose text is embedded.

    Never raises: reuse saves a model call, and a lookup that fails costs the
    call it would have saved, nothing more.
    """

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
