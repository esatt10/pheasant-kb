"""Authorized, ephemeral file discovery for the builder."""

from __future__ import annotations

from pheasant.persistence import fluid as storage
from pheasant.services import fluid as fluid_service
from pheasant.services.fluid_search import MAX_CANDIDATES


def search(service, actor, query, depth, knowledge_bases, files, limit=10):
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query is required")
    if depth not in ("shallow", "deep"):
        raise ValueError("invalid search depth")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_CANDIDATES:
        raise ValueError(f"limit must be between 1 and {MAX_CANDIDATES}")
    if (
        not isinstance(knowledge_bases, list)
        or len(knowledge_bases) > fluid_service.MAX_ORIGINS
        or any(not isinstance(k, str) or not k for k in knowledge_bases)
        or len(set(knowledge_bases)) != len(knowledge_bases)
    ):
        raise ValueError("invalid knowledge bases")
    if not isinstance(files, list) or len(files) > fluid_service.MAX_FILES:
        raise ValueError("invalid files")
    selected = set()
    for item in files:
        if (
            not isinstance(item, dict)
            or set(item) != {"origin", "id", "source", "path"}
            or any(not isinstance(v, str) or not v for v in item.values())
        ):
            raise ValueError("invalid exact file identity")
        fluid_service._path(item["path"])
        key = tuple(item[k] for k in ("origin", "id", "source", "path"))
        if key in selected or item["origin"] not in knowledge_bases:
            raise ValueError("invalid exact file identity")
        selected.add(key)
    actor = service._actor(actor)
    expressions = {}
    for kb in knowledge_bases:
        leaf = {"type": "leaf", "kb": kb}
        if files:
            entries = [
                {"id": i, "source": s, "path": p} for o, i, s, p in sorted(selected) if o == kb
            ]
            if not entries:
                continue
            leaf = {"type": "files", "input": leaf, "files": entries}
        expressions[kb] = leaf

    def resolve():
        with service.state.backend.conn as conn:
            storage.lock(conn)
            resolved = service._resolve(actor, {}, expressions, None)["documents"]
        paths = {}
        for docs in resolved.values():
            for doc in docs:
                for path in doc["permitted_paths"]:
                    if not path.get("sha256"):
                        raise ValueError("document revision unavailable")
                    key = (doc["origin"], doc["id"], path["source"], path["path"], path["sha256"])
                    paths[key] = {
                        "origin": key[0],
                        "id": key[1],
                        "source": key[2],
                        "path": key[3],
                        "sha256": key[4],
                    }
        return paths

    allowed = resolve()
    if files and {(o, i, s, p) for o, i, s, p, _ in allowed} != selected:
        raise ValueError("document unavailable")
    if depth == "shallow":
        terms = query.casefold().split()
        results = [
            value
            for key, value in sorted(allowed.items())
            if all(term in (key[2] + " " + key[3]).casefold() for term in terms)
        ][:limit]
    else:
        keys = list(allowed)
        identities = {}
        for origin, doc_id, source, path, digest in keys:
            identity = (doc_id, source, path, digest)
            if identity in identities and identities[identity] != origin:
                raise ValueError("ambiguous document identity")
            identities[identity] = origin
        rows = []
        if keys:
            if not service.state.rows("SELECT to_regclass('idx_chunks_fts_vector') AS name")[0][
                "name"
            ]:
                raise ValueError("composition lexical index unavailable")
            rows = service.state.rows(
                "WITH allowed AS (SELECT * FROM unnest(?::text[],?::text[],?::text[],?::text[])"
                " AS m(id,source,path,digest)), q AS "
                "(SELECT plainto_tsquery('simple', ?) AS query),"
                " matches AS (SELECT DISTINCT ON (a.id,a.source_id,a.relative_path,a.sha256)"
                " a.id,a.source_id,a.relative_path,a.sha256,f.text,"
                " ts_rank_cd(f.search_vector,q.query) AS score FROM allowed m"
                " JOIN artifacts a ON a.id=m.id AND a.source_id=m.source"
                " AND a.relative_path=m.path AND a.sha256=m.digest"
                " JOIN chunks_fts f ON f.artifact_id=a.id AND f.source_id=a.source_id"
                " CROSS JOIN q WHERE f.search_vector @@ q.query"
                " ORDER BY a.id,a.source_id,a.relative_path,a.sha256,score DESC,f.chunk_id)"
                " SELECT * FROM matches ORDER BY score DESC,id,source_id,relative_path LIMIT ?",
                (
                    [k[1] for k in keys],
                    [k[2] for k in keys],
                    [k[3] for k in keys],
                    [k[4] for k in keys],
                    query,
                    limit,
                ),
            )
        results = []
        for row in rows:
            identity = (row["id"], row["source_id"], row["relative_path"], row["sha256"])
            origin = identities[identity]
            results.append(
                {
                    **allowed[(origin, *identity)],
                    "snippet": row["text"][:500],
                    "score": row["score"],
                }
            )
    if resolve() != allowed:
        raise ValueError("access or document revision changed during search; retry")
    return {"results": results, "depth": depth}
