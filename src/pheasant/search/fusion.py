from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pheasant.search.ranking import DEFAULT_RANKING, RankingParameters

ARM_ORDER: tuple[str, ...] = ("text", "vector", "graph")


@dataclass(frozen=True)
class Candidate:
    key: str
    node_id: str = ""
    kind: str = ""


@dataclass(frozen=True)
class Fused:
    key: str
    node_id: str
    kind: str
    score: float
    best_rank: int
    contributors: tuple[str, ...]
    arm: str
    position: int

    @property
    def retrieved_by(self) -> str:
        return "+".join(self.contributors)


@dataclass(frozen=True)
class Fusion:
    ordered: tuple[Fused, ...]
    selected: tuple[Fused, ...]


def fuse(
    candidates: Mapping[str, Sequence[Candidate]],
    *,
    max_results: int,
    ranking: RankingParameters = DEFAULT_RANKING,
    arms: tuple[str, ...] = ARM_ORDER,
) -> Fusion:
    scores: dict[str, float] = {}
    best_rank: dict[str, int] = {}
    contributors: dict[str, list[str]] = {}
    representative: dict[str, tuple[str, int, Candidate]] = {}

    for arm in arms:
        arm_weight = ranking.arm_weight(arm)
        for position, candidate in enumerate(candidates.get(arm) or ()):
            key = candidate.key
            if not key:
                continue
            rank = position + 1
            scores[key] = scores.get(key, 0.0) + arm_weight / (ranking.rrf_k + rank)
            best_rank[key] = min(best_rank.get(key, rank), rank)
            if arm not in contributors.setdefault(key, []):
                contributors[key].append(arm)
            held = representative.get(key)
            if held is None or (arm != "graph" and held[2].kind == "node"):
                representative[key] = (arm, position, candidate)

    ordered = tuple(
        Fused(
            key=key,
            node_id=candidate.node_id,
            kind=candidate.kind,
            score=scores[key],
            best_rank=best_rank[key],
            contributors=tuple(sorted(contributors[key])),
            arm=arm,
            position=position,
        )
        for key, (arm, position, candidate) in sorted(
            representative.items(),
            key=lambda entry: (-scores[entry[0]], best_rank[entry[0]], entry[0]),
        )
    )

    selected: list[Fused] = []
    seen_nodes: set[str] = set()
    for item in ordered:
        if len(selected) >= max_results:
            break
        if item.kind != "relationship" and item.node_id and item.node_id in seen_nodes:
            continue
        if item.node_id:
            seen_nodes.add(item.node_id)
        selected.append(item)

    return Fusion(ordered=ordered, selected=tuple(selected))
