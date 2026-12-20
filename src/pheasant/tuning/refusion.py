from __future__ import annotations

from typing import Any

from pheasant.search import fusion
from pheasant.search.ranking import RankingParameters

ARM_ORDER: tuple[str, ...] = fusion.ARM_ORDER


def refuse(
    fusion_input: dict[str, list[list[str]]],
    max_results: int,
    ranking: RankingParameters,
    arms: tuple[str, ...] = ARM_ORDER,
) -> list[str]:
    candidates = {
        arm: [
            fusion.Candidate(key=key, node_id=node_id, kind=kind)
            for entry in (fusion_input.get(arm) or [])
            for key, node_id, kind in [(list(entry) + ["", "", ""])[:3]]
            if key
        ]
        for arm in arms
    }
    merged = fusion.fuse(candidates, max_results=max_results, ranking=ranking, arms=arms)
    return [item.node_id for item in merged.selected]


def refusable(stages: dict[str, Any]) -> bool:
    if not stages:
        return False
    if stages.get("fusion_input_truncated"):
        return False
    fusion_input = stages.get("fusion_input")
    if not isinstance(fusion_input, dict) or not any(fusion_input.values()):
        return False
    return bool(stages.get("max_results"))


def verify_equivalence(stages: dict[str, Any], ranking: RankingParameters) -> tuple[bool, str]:
    if not refusable(stages):
        return False, "capture is not re-fusable"
    served = [str(item) for item in stages.get("returned") or []]
    computed = refuse(
        stages["fusion_input"],
        int(stages.get("max_results") or len(served) or 10),
        ranking,
    )
    if computed == served:
        return True, ""
    for index, (left, right) in enumerate(zip(computed, served, strict=False), start=1):
        if left != right:
            return False, (
                f"re-fusion diverges at rank {index}: computed {left!r}, region served {right!r}"
            )
    return False, (f"re-fusion returned {len(computed)} ids, the region served {len(served)}")


def restage(
    stages: dict[str, Any], fused_ids: list[str], ranking: RankingParameters
) -> dict[str, Any]:
    rebuilt = dict(stages)
    rebuilt["returned"] = list(fused_ids)
    fusion = dict(stages.get("fusion") or {})
    fusion_input = stages.get("fusion_input") or {}
    deep = refuse(
        fusion_input,
        max(len(fused_ids), sum(len(entries) for entries in fusion_input.values())) or 1,
        ranking,
    )
    fusion["ranked"] = deep
    rebuilt["fusion"] = fusion
    return rebuilt
