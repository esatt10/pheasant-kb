from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from pheasant.tuning.contracts import StageAttribution

STAGES: tuple[str, ...] = (
    "absent_from_corpus",
    "candidates_missing",
    "lexical_candidates",
    "vector_candidates",
    "graph_candidates",
    "filters",
    "fusion",
    "truncation",
    "served",
)

ACTIONABLE_STAGES: frozenset[str] = frozenset(
    {"lexical_candidates", "vector_candidates", "filters", "fusion", "truncation"}
)

ARM_STAGES: dict[str, str] = {
    "text": "lexical_candidates",
    "vector": "vector_candidates",
    "graph": "graph_candidates",
}


def _position(ordered: Iterable[str], target: str) -> int | None:
    for index, item in enumerate(ordered, start=1):
        if item == target:
            return index
    return None


def attribute(
    stages: dict[str, Any],
    target_id: str,
    *,
    max_results: int,
    query_id: str = "",
    indexed: Callable[[str], bool] | None = None,
) -> StageAttribution:
    candidates: dict[str, list[str]] = stages.get("candidates") or {}
    surviving: dict[str, list[str]] = stages.get("surviving") or {}
    filters: dict[str, dict[str, list[str]]] = stages.get("filters") or {}
    fusion: dict[str, Any] = stages.get("fusion") or {}
    returned: list[str] = list(stages.get("returned") or [])
    paths: dict[str, str] = stages.get("paths") or {}

    arms_with_target = sorted(arm for arm, ids in candidates.items() if target_id in ids)
    arms_run = sorted(stages.get("arms_run") or candidates.keys())
    arms_missing = sorted(set(arms_run) - set(arms_with_target))
    detail: dict[str, Any] = {
        "arms_run": arms_run,
        "arms_with_target": arms_with_target,
        "arms_missing_target": arms_missing,
        "arms_failed": sorted(stages.get("arms_failed") or []),
        "path": paths.get(target_id, ""),
    }

    def result(stage: str, reason: str, **extra: Any) -> StageAttribution:
        return StageAttribution(
            query_id=query_id,
            target_id=target_id,
            stage=stage,
            reason=reason,
            actionable=stage in ACTIONABLE_STAGES,
            detail={**detail, **extra},
        )

    served_rank = _position(returned, target_id)
    if served_rank is not None:
        return result(
            "served",
            f"returned at rank {served_rank}",
            served_rank=served_rank,
        )

    if not arms_with_target:
        if indexed is not None and not indexed(target_id):
            return result(
                "absent_from_corpus",
                "the target is not in the index, so no arm could return it",
            )
        if indexed is None:
            return result(
                "candidates_missing",
                "no arm returned the target and the corpus was not checked",
            )
        for arm in ("text", "vector", "graph"):
            if arm in arms_run:
                return result(
                    ARM_STAGES[arm],
                    f"indexed, but no arm returned it within the {arm} arm's fetch window",
                )
        return result("candidates_missing", "no arm ran for this query")

    still_present = any(target_id in ids for ids in surviving.values())
    if not still_present:
        removed_by = sorted(
            name
            for name, per_arm in filters.items()
            if any(target_id in dropped for dropped in per_arm.values())
        )
        return result(
            "filters",
            "an arm returned the target and "
            + (f"the {', '.join(removed_by)} filter removed it" if removed_by else "it was dropped")
            + " before fusion",
            removed_by=removed_by,
        )

    fused = list(fusion.get("ranked") or [])
    fused_rank = _position(fused, target_id)
    if fused_rank is None:
        return result(
            "fusion",
            "survived the filters but does not appear in the reported fused order",
        )
    if fused_rank > max_results:
        return result(
            "fusion",
            f"fused at rank {fused_rank}, below the {max_results} results requested",
            fused_rank=fused_rank,
            scores=fusion.get("scores", {}).get(target_id),
        )
    return result(
        "truncation",
        f"fused at rank {fused_rank} but not returned; the merge deduplicated it away",
        fused_rank=fused_rank,
    )


def stage_histogram(attributions: Iterable[StageAttribution]) -> dict[str, Any]:
    counts: dict[str, int] = {stage: 0 for stage in STAGES}
    total = 0
    for item in attributions:
        counts[item.stage] = counts.get(item.stage, 0) + 1
        total += 1
    misses = total - counts.get("served", 0)
    actionable = sum(counts.get(stage, 0) for stage in ACTIONABLE_STAGES)
    ranked = sorted(
        ((stage, count) for stage, count in counts.items() if count and stage != "served"),
        key=lambda pair: (-pair[1], STAGES.index(pair[0]) if pair[0] in STAGES else 99),
    )
    return {
        "counts": {stage: count for stage, count in counts.items() if count},
        "evaluated": total,
        "served": counts.get("served", 0),
        "misses": misses,
        "actionable_misses": actionable,
        "actionable_share": (actionable / misses) if misses else None,
        "dominant_stage": ranked[0][0] if ranked else None,
        "ranked": [{"stage": stage, "count": count} for stage, count in ranked],
    }
