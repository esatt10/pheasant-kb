from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pheasant.artifacts.normalize import NORMALIZER_VERSION, acl_class_for, normalized_text
from pheasant.artifacts.policy import STEERING_KINDS
from pheasant.artifacts.store import MemoryRecord

RULE_ID = "jaccard-medoid-v1"

_TOKEN_SPLIT = re.compile(r"[^A-Za-z0-9]+")

DEFAULT_SIMILARITY_THRESHOLD = 0.6
DEFAULT_MIN_CLUSTER_SIZE = 2


def _tokens(text: str) -> frozenset[str]:
    normalized = normalized_text(text)
    return frozenset(part for part in _TOKEN_SPLIT.split(normalized) if len(part) > 1)


def _bucket_key(record: MemoryRecord) -> tuple[str, str, str, str]:
    return (
        record.scope,
        record.subject or "",
        record.kind,
        acl_class_for(record.scope, record.written_by),
    )


def _scoped_bucket_key(
    record: MemoryRecord, *, kb_id: str = "", composition_scope: str = ""
) -> tuple[str, str, str, str, str, str]:
    return (kb_id, composition_scope, *_bucket_key(record))


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    shared = len(a & b)
    if not shared:
        return 0.0
    union_size = len(a | b)
    return round(shared / union_size, 6) if union_size else 0.0


def mean_pairwise_jaccard(texts: list[str]) -> float:
    if len(texts) < 2:
        return 0.0
    token_sets = [_tokens(text) for text in texts]
    scores = [
        _jaccard(token_sets[i], token_sets[j])
        for i in range(len(token_sets))
        for j in range(i + 1, len(token_sets))
    ]
    return round(sum(scores) / len(scores), 6) if scores else 0.0


def _connected_components(pairs: set[tuple[str, str]], node_ids: list[str]) -> list[list[str]]:
    parent = {node_id: node_id for node_id in node_ids}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in sorted(pairs):
        ra, rb = find(a), find(b)
        if ra == rb:
            continue
        if ra < rb:
            parent[rb] = ra
        else:
            parent[ra] = rb

    groups: dict[str, list[str]] = {}
    for node_id in node_ids:
        groups.setdefault(find(node_id), []).append(node_id)
    return [sorted(members) for members in groups.values() if len(members) > 1]


@dataclass(frozen=True)
class ClusterPlan:
    canonical_id: str
    member_ids: tuple[str, ...]
    absorbed_observations: int


def find_clusters(
    records: list[MemoryRecord],
    observations: dict[str, int],
    tiers: dict[str, str],
    *,
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    min_cluster_size: int = DEFAULT_MIN_CLUSTER_SIZE,
    kb_id: str = "",
    composition_scope: str = "",
) -> list[ClusterPlan]:
    live = [
        record
        for record in records
        if record.kind not in STEERING_KINDS and tiers.get(record.record_id, "hot") == "hot"
    ]
    buckets: dict[tuple[str, str, str, str, str, str], list[MemoryRecord]] = {}
    for record in live:
        rec_kb = kb_id or str(getattr(record, "kb_id", "") or "")
        rec_comp = composition_scope or str(getattr(record, "composition_scope", "") or "")
        buckets.setdefault(
            _scoped_bucket_key(record, kb_id=rec_kb, composition_scope=rec_comp), []
        ).append(record)

    plans: list[ClusterPlan] = []
    for key in sorted(buckets):
        members = buckets[key]
        if len(members) < 2:
            continue
        token_sets = {record.record_id: _tokens(record.text) for record in members}

        postings: dict[str, set[str]] = {}
        for record_id, toks in token_sets.items():
            for tok in toks:
                postings.setdefault(tok, set()).add(record_id)

        candidate_pairs: set[tuple[str, str]] = set()
        seen: set[tuple[str, str]] = set()
        for record_id, toks in token_sets.items():
            candidates = {c for tok in toks for c in postings.get(tok, ()) if c != record_id}
            for candidate_id in candidates:
                pair = (
                    (record_id, candidate_id)
                    if record_id < candidate_id
                    else (
                        candidate_id,
                        record_id,
                    )
                )
                if pair in seen:
                    continue
                seen.add(pair)
                if _jaccard(token_sets[pair[0]], token_sets[pair[1]]) >= similarity_threshold:
                    candidate_pairs.add(pair)
        if not candidate_pairs:
            continue

        node_ids = sorted(token_sets)
        for component in _connected_components(candidate_pairs, node_ids):
            if len(component) < min_cluster_size:
                continue
            sums: dict[str, float] = dict.fromkeys(component, 0.0)
            for i, a in enumerate(component):
                for b in component[i + 1 :]:
                    score = _jaccard(token_sets[a], token_sets[b])
                    sums[a] += score
                    sums[b] += score
            medoid = min(component, key=lambda rid: (-round(sums[rid], 6), rid))
            others = sorted(rid for rid in component if rid != medoid)
            absorbed = sum(observations.get(rid, 0) for rid in others) + len(others)
            plans.append(
                ClusterPlan(
                    canonical_id=medoid,
                    member_ids=tuple(others),
                    absorbed_observations=absorbed,
                )
            )
    return plans


def params_hash(*, similarity_threshold: float, min_cluster_size: int) -> str:
    key = (
        f"{RULE_ID}|norm={NORMALIZER_VERSION}|threshold={similarity_threshold}|"
        f"min_cluster={min_cluster_size}"
    )
    return hashlib.blake2b(key.encode("utf-8"), digest_size=8).hexdigest()


def run_compaction(
    engine: Any,
    records: list[MemoryRecord],
    settings: Any,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    instant = (now or datetime.now(tz=UTC)).astimezone(UTC)
    threshold = float(
        getattr(settings, "compaction_similarity_threshold", DEFAULT_SIMILARITY_THRESHOLD)
        or DEFAULT_SIMILARITY_THRESHOLD
    )
    min_size = int(
        getattr(settings, "compaction_min_cluster_size", DEFAULT_MIN_CLUSTER_SIZE)
        or DEFAULT_MIN_CLUSTER_SIZE
    )
    rows = engine.state.memory_compaction_rows()
    observations = {str(row["record_id"]): int(row.get("observations") or 0) for row in rows}
    tiers = {str(row["record_id"]): str(row.get("tier") or "hot") for row in rows}

    plans = find_clusters(
        records,
        observations,
        tiers,
        similarity_threshold=threshold,
        min_cluster_size=min_size,
    )
    hash_ = params_hash(similarity_threshold=threshold, min_cluster_size=min_size)
    when = instant.replace(microsecond=0).isoformat().replace("+00:00", "Z")

    subsumed: list[str] = []
    for plan in plans:
        demoted = engine.state.subsume_records(
            plan.canonical_id,
            list(plan.member_ids),
            absorbed_observations=plan.absorbed_observations,
            now=when,
            rule_id=RULE_ID,
            params_hash=hash_,
        )
        if demoted:
            subsumed.extend(plan.member_ids)

    if subsumed:
        try:
            engine.graph_builder.add_memory_edges(
                engine.state, engine.config.memory.about_max_targets
            )
        except Exception:
            pass

    return {"clusters": len(plans), "subsumed": sorted(subsumed)}
