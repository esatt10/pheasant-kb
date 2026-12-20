from __future__ import annotations

import logging
from hashlib import blake2b
from typing import Any

from pheasant.evaluation.contracts import SnapshotManifest, digest, utc_now

logger = logging.getLogger(__name__)

EMPTY_DIGEST = "0" * 16


def digest_of_query(state: Any, sql: str, params: tuple[Any, ...] = ()) -> str:
    hasher = blake2b(digest_size=8)
    seen = False
    for row in state.rows(sql, params):
        seen = True
        for value in row.values():
            hasher.update(b"" if value is None else str(value).encode("utf-8"))
            hasher.update(b"\x1f")
        hasher.update(b"\x1e")
    return hasher.hexdigest() if seen else EMPTY_DIGEST


def _count(state: Any, sql: str, params: tuple[Any, ...] = ()) -> int:
    rows = state.rows(sql, params)
    return int(rows[0]["c"]) if rows else 0


def _corpus_section(state: Any) -> dict[str, Any]:
    return {
        "content_manifest_digest": digest_of_query(
            state, "SELECT id, sha256, status FROM artifacts ORDER BY id"
        ),
        "artifact_count": _count(state, "SELECT COUNT(*) AS c FROM artifacts"),
        "chunk_count": _count(state, "SELECT COUNT(*) AS c FROM chunks"),
        "source_manifest_digest": digest_of_query(
            state, "SELECT id, name, type, enabled, config_json FROM sources ORDER BY id"
        ),
    }


def _graph_section(state: Any, graph: Any) -> dict[str, Any]:
    if graph is None:
        return {}
    try:
        nodes = graph.number_of_nodes()
        edges = graph.number_of_edges()
        node_types = dict(graph.type_counts())
        edge_types: dict[str, int] = {}
        with graph.reading():
            for _endpoints, edge_map in graph.iter_edges():
                for attrs in edge_map.values():
                    key = str((attrs or {}).get("type") or "unknown")
                    edge_types[key] = edge_types.get(key, 0) + 1
    except Exception:  # noqa: BLE001 - a manifest must not fail a run
        logger.warning("evaluation: graph section unavailable", exc_info=True)
        return {}
    return {
        "graph_digest": digest(
            sorted(node_types.items()), sorted(edge_types.items()), nodes, edges
        ),
        "node_count": int(nodes),
        "edge_count": int(edges),
        "relation_schema_digest": digest(sorted(edge_types)),
        "node_types": dict(sorted(node_types.items())),
        "edge_types": dict(sorted(edge_types.items())),
    }


def _retrieval_section(state: Any, config: Any) -> dict[str, Any]:
    search = config.search
    embeddings = getattr(search, "embeddings", None)
    vector_store = getattr(search, "vector_store", None)
    ingestion = config.ingestion
    return {
        "lexical_index_digest": digest_of_query(
            state, "SELECT id, text_hash FROM chunks ORDER BY id"
        ),
        "vector_index_digest": (
            digest(
                getattr(embeddings, "provider", None),
                getattr(embeddings, "model", None),
                getattr(vector_store, "provider", None),
            )
            if embeddings is not None and getattr(embeddings, "enabled", False)
            else EMPTY_DIGEST
        ),
        "encoding_profile_id": (
            f"{getattr(embeddings, 'provider', 'none')}:{getattr(embeddings, 'model', 'none')}"
            if embeddings is not None
            else "none"
        ),
        "encoding_profile_digest": digest(
            getattr(embeddings, "provider", None),
            getattr(embeddings, "model", None),
            getattr(embeddings, "enabled", False),
            getattr(embeddings, "dimensions", None),
        ),
        "chunking_profile_digest": digest(
            getattr(ingestion, "chunk_size", None),
            getattr(ingestion, "chunk_overlap", None),
            getattr(ingestion, "chunk_strategy", None),
        ),
        "fusion_profile_digest": digest("rrf", _rrf_k()),
        "arm_limits_digest": digest(
            getattr(search, "max_results", None),
            getattr(search, "default_mode", None),
            getattr(search, "wasm_relationship_search", None),
        ),
    }


def _rrf_k() -> int:
    from pheasant.search.hybrid import RRF_K

    return int(RRF_K)


def _memory_section(state: Any, config: Any) -> dict[str, Any]:
    memory = config.memory
    try:
        records = state.rows(
            "SELECT record_id, scope, kind, valid_from, valid_until, supersedes, tier, "
            "subsumed_by FROM memory_records ORDER BY record_id"
        )
    except Exception:  # noqa: BLE001 - a region without memory has no table rows
        logger.debug("evaluation: no memory records", exc_info=True)
        records = []
    hot = sum(1 for row in records if (row["tier"] or "hot") == "hot")
    cold = sum(1 for row in records if (row["tier"] or "hot") == "cold")
    superseded = {str(row["supersedes"]) for row in records if row["supersedes"]}
    steering = [
        row for row in records if str(row["kind"] or "") in ("alias", "preference", "exclusion")
    ]
    return {
        "record_manifest_digest": digest(
            [
                [
                    row["record_id"],
                    row["scope"],
                    row["kind"],
                    row["valid_from"],
                    row["valid_until"],
                    row["supersedes"],
                    row["tier"],
                    row["subsumed_by"],
                ]
                for row in records
            ]
        )
        if records
        else EMPTY_DIGEST,
        "current_hot_count": hot,
        "cold_count": cold,
        "retained_invalid_count": len(superseded),
        "steering_manifest_digest": digest([row["record_id"] for row in steering])
        if steering
        else EMPTY_DIGEST,
        "memory_policy_digest": digest(
            getattr(memory, "default_policy", None),
            getattr(memory, "steering_enabled", None),
            getattr(memory, "enabled", None),
            getattr(memory, "session_ttl_days", None),
        ),
    }


def _security_section(config: Any) -> dict[str, Any]:
    security = config.security
    return {
        "acl_policy_digest": digest(
            getattr(security, "acl_enforced", None),
            getattr(security, "default_visibility", None),
            sorted(str(p) for p in getattr(security, "allow_workspace_roots", []) or []),
        )
    }


def build_snapshot(
    state: Any,
    config: Any,
    *,
    graph: Any = None,
    effective_as_of: str | None = None,
    evaluation_digests: dict[str, Any] | None = None,
) -> SnapshotManifest:
    created_at = utc_now()
    as_of = effective_as_of or created_at
    incomplete: list[str] = []

    def section(name: str, builder: Any) -> dict[str, Any]:
        try:
            value = builder()
        except Exception:  # noqa: BLE001 - a missing input is recorded, not raised
            logger.warning("evaluation: snapshot section %r failed", name, exc_info=True)
            incomplete.append(name)
            return {}
        if not value:
            incomplete.append(name)
        return value

    corpus = section("corpus", lambda: _corpus_section(state))
    graph_section = section("graph", lambda: _graph_section(state, graph))
    retrieval = section("retrieval", lambda: _retrieval_section(state, config))
    memory = section("memory", lambda: _memory_section(state, config))
    security = section("security", lambda: _security_section(config))
    evaluation = dict(evaluation_digests or {})
    if not evaluation:
        incomplete.append("evaluation")

    snapshot_id = "kb-" + digest(corpus, graph_section, retrieval, memory, security, evaluation)
    return SnapshotManifest(
        snapshot_id=snapshot_id,
        kb_id=config.knowledge_base_id,
        created_at=created_at,
        effective_as_of=as_of,
        corpus=corpus,
        graph=graph_section,
        retrieval=retrieval,
        memory=memory,
        security=security,
        evaluation=evaluation,
        incomplete=tuple(sorted(set(incomplete))),
    )


def material_change(previous: SnapshotManifest | None, current: SnapshotManifest) -> list[str]:
    if previous is None:
        return ["initial"]
    watched = {
        "corpus.content_manifest_digest",
        "corpus.source_manifest_digest",
        "graph.graph_digest",
        "retrieval.lexical_index_digest",
        "retrieval.vector_index_digest",
        "retrieval.encoding_profile_digest",
        "retrieval.chunking_profile_digest",
        "retrieval.fusion_profile_digest",
        "memory.record_manifest_digest",
        "memory.steering_manifest_digest",
        "memory.memory_policy_digest",
        "security.acl_policy_digest",
    }
    return [name for name in previous.differences(current) if name in watched]
