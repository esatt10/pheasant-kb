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
    unmeant: bool = False
    many: int = 1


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
    many: int = 1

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
    meant = {c.key for c in candidates.get("vector") or ()}
    usual = sum(ranking.arm_weight(arm) for arm in arms if candidates.get(arm))
    reachable = usual - (ranking.arm_weight("vector") if meant else 0.0)
    even = usual / reachable if meant and reachable > 0 else 1.0

    for arm in arms:
        arm_weight = ranking.arm_weight(arm)
        for position, candidate in enumerate(candidates.get(arm) or ()):
            key = candidate.key
            if not key:
                continue
            rank = position + 1
            share = even if candidate.unmeant and key not in meant else 1.0
            scores[key] = scores.get(key, 0.0) + share * arm_weight / (ranking.rrf_k + rank)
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
            many=candidate.many,
        )
        for key, (arm, position, candidate) in sorted(
            representative.items(),
            key=lambda entry: (-scores[entry[0]], best_rank[entry[0]], entry[0]),
        )
    )

    selected: list[Fused] = []
    seen_nodes: dict[str, int] = {}
    for item in ordered:
        if len(selected) >= max_results:
            break
        if item.kind != "relationship" and item.node_id:
            if seen_nodes.get(item.node_id, 0) >= item.many:
                continue
            seen_nodes[item.node_id] = seen_nodes.get(item.node_id, 0) + 1
        selected.append(item)

    return Fusion(ordered=ordered, selected=tuple(selected))
