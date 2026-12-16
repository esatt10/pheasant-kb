"""Offline exact vector scan over authorized composition chunk identities."""

from __future__ import annotations

import math
import os
from typing import Any

MAX_CHUNKS = 10000


def candidates(fluid: Any, query: str, keys: list[tuple], limit: int) -> tuple[list[dict], str]:
    """Return only scores over SQL-authorized chunk IDs; never call a remote provider."""
    if os.environ.get("PHEASANT_FLUID_VECTOR") != "1":
        return [], "disabled"
    context = getattr(fluid, "context", None)
    searcher = getattr(getattr(context, "searcher", None), "vector", None)
    if searcher is None:
        return [], "vector_unavailable"
    from pheasant.search.vector_store import (
        LanceDBVectorStore,
        NumpyVectorStore,
        StubEmbedder,
        VectorSearcher,
    )

    # An opt-in vector search must never turn a private question into an
    # outbound embedding or object-storage request. Only known local code and
    # local stores are accepted; this also avoids assuming provider policy.
    embedder = getattr(searcher, "embedder", None)
    store = getattr(searcher, "store", None)
    if type(searcher) is not VectorSearcher or type(embedder) is not StubEmbedder:
        return [], "offline_embedder_required"
    if type(store) not in (NumpyVectorStore, LanceDBVectorStore) or getattr(store, "remote", False):
        return [], "local_vector_store_required"
    if not keys:
        return [], "ready"
    rows = fluid.state.rows(
        "WITH allowed AS (SELECT * FROM unnest(?::text[],?::text[],?::text[],?::text[])"
        " AS m(id,source,path,digest))"
        " SELECT f.chunk_id,f.artifact_id,f.source_id,a.relative_path,a.sha256,"
        " f.text,f.heading_path FROM allowed m JOIN artifacts a ON a.id=m.id"
        " AND a.source_id=m.source AND a.relative_path=m.path AND a.sha256=m.digest"
        " JOIN chunks_fts f ON f.artifact_id=a.id AND f.source_id=a.source_id"
        " ORDER BY f.chunk_id LIMIT ?",
        (
            [k[0] for k in keys],
            [k[1] for k in keys],
            [k[2] for k in keys],
            [k[3] for k in keys],
            MAX_CHUNKS + 1,
        ),
    )
    if len(rows) > MAX_CHUNKS:
        return [], "authorized_chunk_limit_exceeded"
    if not rows:
        return [], "ready"
    ids = [str(row["chunk_id"]) for row in rows]
    vectors = store.vectors_for(ids)
    if not vectors:
        return [], "no_vectors"
    query_vector = searcher.embed_query(query)
    norm = math.sqrt(sum(float(v) ** 2 for v in query_vector))
    if not norm or not math.isfinite(norm):
        return [], "empty_query_vector"
    ranked = []
    for row in rows:
        vector = vectors.get(str(row["chunk_id"]))
        if vector is None:
            continue
        if len(vector) != len(query_vector):
            raise ValueError("composition vector dimensions do not match")
        size = math.sqrt(sum(float(v) ** 2 for v in vector))
        if not size or not math.isfinite(size):
            continue
        score = sum(float(a) * float(b) for a, b in zip(vector, query_vector, strict=True)) / (
            norm * size
        )
        if math.isfinite(score):
            ranked.append({**dict(row), "score": score})
    ranked.sort(key=lambda row: (-row["score"], row["chunk_id"]))
    return ranked[:limit], "ready"
