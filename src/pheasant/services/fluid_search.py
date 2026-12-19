"""Composition-scoped lexical retrieval over exact authorized revisions."""

from __future__ import annotations

from typing import Any

MAX_CANDIDATES = 100


def _resolve_scope(
    fluid: Any,
    actor: str,
    composition_id: str | None,
    expression: dict[str, Any] | None,
    origins: set[str] | None,
    target: dict[str, Any] | None = None,
    bounds: set[tuple[str, str]] | None = None,
) -> tuple[dict[str, Any], str, list[dict[str, Any]]]:
    if bool(composition_id) == (expression is not None):
        raise ValueError("provide exactly one of composition_id or expression")
    if composition_id:
        scope = (
            fluid.explain(actor, composition_id, bounds=bounds)
            if bounds is not None
            else fluid.explain(actor, composition_id)
        )
        key = composition_id
    else:
        from pheasant.persistence import fluid as fluid_storage

        fluid._actor(actor)
        with fluid.state.backend.conn as conn:
            fluid_storage.lock(conn)
            scope = fluid._resolve(actor, fluid._heads(conn, actor), {"draft": expression}, bounds)
        key = "draft"
    documents = [d for d in scope["documents"][key] if origins is None or d["origin"] in origins]
    if target is not None:
        _, _, selected = _resolve_scope(fluid, actor, None, target, origins, bounds=bounds)
        members = {(d["origin"], d["id"]) for d in selected}
        documents = [d for d in documents if (d["origin"], d["id"]) in members]
    return scope, key, documents


def search(
    fluid: Any,
    actor: str,
    composition_id: str | None = None,
    query: str = "",
    limit: int = 10,
    origins: set[str] | None = None,
    *,
    expression: dict[str, Any] | None = None,
    target: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
    record_receipt: bool = True,
) -> dict:
    """Resolve, rank only the resolved revisions, and revalidate before delivery."""
    if bool(composition_id) == (expression is not None):
        raise ValueError("provide exactly one of composition_id or expression")
    if not isinstance(query, str) or not query.strip():
        raise ValueError("composition id and query are required")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_CANDIDATES:
        raise ValueError(f"limit must be between 1 and {MAX_CANDIDATES}")
    scope, scope_key, documents = _resolve_scope(
        fluid, actor, composition_id, expression, origins, target=target
    )
    identities = {}
    for doc in documents:
        if not all(doc.get(key) for key in ("origin", "id")):
            raise ValueError("document revision unavailable")
        for path in doc.get("permitted_paths", [doc]):
            if not all(path.get(key) for key in ("source", "path", "sha256")):
                raise ValueError("document revision unavailable")
            key = (doc["id"], path["source"], path["path"], path["sha256"])
            if key in identities and identities[key]["origin"] != doc["origin"]:
                raise ValueError("ambiguous document identity")
            identities[key] = doc
    rows = []
    keys = list(identities)
    if identities:
        if not fluid.state.rows("SELECT to_regclass('idx_chunks_fts_vector') AS name")[0]["name"]:
            raise ValueError("composition lexical index unavailable")
        rows = fluid.state.rows(
            "WITH allowed AS (SELECT * FROM unnest(?::text[],?::text[],?::text[],?::text[])"
            " AS m(id,source,path,digest)), q AS (SELECT plainto_tsquery('simple', ?) AS query)"
            " SELECT f.chunk_id,f.artifact_id,f.source_id,a.relative_path,a.sha256,"
            " f.text,f.heading_path,ts_rank_cd(f.search_vector,q.query) AS score"
            " FROM allowed m JOIN artifacts a ON a.id=m.id AND a.source_id=m.source"
            " AND a.relative_path=m.path AND a.sha256=m.digest"
            " JOIN chunks_fts f ON f.artifact_id=a.id AND f.source_id=a.source_id"
            " CROSS JOIN q WHERE f.search_vector @@ q.query"
            " ORDER BY score DESC,f.chunk_id LIMIT ?",
            (
                [k[0] for k in keys],
                [k[1] for k in keys],
                [k[2] for k in keys],
                [k[3] for k in keys],
                query,
                limit,
            ),
        )
    from pheasant.services import fluid_vector

    vector_rows, vector_state = fluid_vector.candidates(fluid, query, keys, limit)
    if vector_rows:
        from pheasant.search.fusion import Candidate, fuse
        from pheasant.search.ranking import DEFAULT_RANKING

        context = getattr(fluid, "context", None)
        searcher = getattr(context, "searcher", None)
        resolver = getattr(searcher, "ranking_parameters", None)
        ranking = resolver() if callable(resolver) else DEFAULT_RANKING
        arms = {"text": rows, "vector": vector_rows}
        by_arm = {
            arm: [Candidate(key=str(row["chunk_id"]), kind="chunk") for row in candidates]
            for arm, candidates in arms.items()
        }
        selected = fuse(by_arm, max_results=limit, ranking=ranking).selected
        rows = [
            {
                **dict(arms[item.arm][item.position]),
                "score": item.score,
                "retrieved_by": item.retrieved_by,
            }
            for item in selected
        ]
    current, _, current_docs = _resolve_scope(
        fluid,
        actor,
        composition_id,
        expression,
        origins,
        target=target,
        bounds={(d["origin"], d["id"]) for d in documents},
    )
    if (composition_id and current.get("revision") != scope.get("revision")) or current.get(
        "revisions"
    ) != scope.get("revisions"):
        raise ValueError("composition changed during search; retry")

    def paths(docs):
        return {
            (d["origin"], d["id"], p["source"], p["path"], p.get("sha256"))
            for d in docs
            for p in d.get("permitted_paths", [d])
        }

    allowed_now = paths(current_docs)
    expected = paths(documents)
    if allowed_now != expected:
        raise ValueError("composition access or document revision changed; retry")
    results = []
    for row in rows:
        key = (row["artifact_id"], row["source_id"], row["relative_path"], row["sha256"])
        doc = identities[key]
        if (
            doc["origin"],
            doc["id"],
            row["source_id"],
            row["relative_path"],
            row["sha256"],
        ) in allowed_now:
            results.append(
                {
                    **dict(row),
                    "origin": doc["origin"],
                    "path": row["relative_path"],
                    "permitted_paths": doc.get("permitted_paths", []),
                }
            )
    response = {
        "composition_id": composition_id,
        "revision": scope.get("revision") if composition_id else None,
        "reference_revisions": scope.get("revisions", {}),
        "results": results,
        "coverage": {
            "backend": "lexical_tsvector+vector_exact" if vector_rows else "lexical_tsvector",
            "reduced": True,
            "vector": vector_state,
        },
    }
    if record_receipt and composition_id:
        from pheasant.services import fluid_evidence

        response["run_id"] = fluid_evidence.record(
            fluid,
            actor,
            kind="search",
            composition_id=composition_id,
            question=query,
            limit=limit,
            result=response,
            idempotency_key=idempotency_key,
            origins=origins,
        )
        fluid_evidence.get(fluid, actor, response["run_id"])
        fluid_evidence.mark_retained_ready(fluid, actor, response["run_id"])
    return response
