from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

K_VALUES: tuple[int, ...] = (5, 10)


@dataclass
class QueryScore:
    query_id: str
    reciprocal_rank: float = 0.0
    first_rank: int | None = None
    recall: dict[int, float] = field(default_factory=dict)
    positives: int = 0
    returned: int = 0


def score_query(ranked_ids: list[str], positives: list[str]) -> QueryScore | None:
    wanted = set(positives)
    if not wanted:
        return None
    score = QueryScore(query_id="", positives=len(wanted), returned=len(ranked_ids))
    for index, node_id in enumerate(ranked_ids, start=1):
        if node_id in wanted:
            score.first_rank = index
            score.reciprocal_rank = 1.0 / index
            break
    for k in K_VALUES:
        hits = wanted & set(ranked_ids[:k])
        score.recall[k] = len(hits) / len(wanted)
    return score


def score_as_dict(score: QueryScore) -> dict[str, Any]:
    return {
        "query_id": score.query_id,
        "reciprocal_rank": score.reciprocal_rank,
        "first_rank": score.first_rank,
        "recall": {str(k): v for k, v in score.recall.items()},
        "positives": score.positives,
        "returned": score.returned,
    }


def score_from_dict(payload: dict[str, Any]) -> QueryScore:
    return QueryScore(
        query_id=str(payload.get("query_id") or ""),
        reciprocal_rank=float(payload.get("reciprocal_rank") or 0.0),
        first_rank=payload.get("first_rank"),
        recall={int(k): float(v) for k, v in (payload.get("recall") or {}).items()},
        positives=int(payload.get("positives") or 0),
        returned=int(payload.get("returned") or 0),
    )


@dataclass
class CohortScore:
    per_query: dict[str, QueryScore] = field(default_factory=dict)
    unevidenced: int = 0
    failed: dict[str, str] = field(default_factory=dict)

    @property
    def evaluated(self) -> int:
        return len(self.per_query)

    def as_dict(self) -> dict[str, Any]:
        return {
            "per_query": [score_as_dict(score) for score in self.per_query.values()],
            "unevidenced": self.unevidenced,
            "failed": dict(self.failed),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> CohortScore:
        restored = cls(
            unevidenced=int(payload.get("unevidenced") or 0),
            failed={str(k): str(v) for k, v in (payload.get("failed") or {}).items()},
        )
        for item in payload.get("per_query") or []:
            score = score_from_dict(item)
            if score.query_id:
                restored.per_query[score.query_id] = score
        return restored

    def aggregate(self) -> dict[str, float]:
        if not self.per_query:
            return {}
        n = len(self.per_query)
        out = {
            "known_positive_reciprocal_rank": sum(
                s.reciprocal_rank for s in self.per_query.values()
            )
            / n
        }
        for k in K_VALUES:
            out[f"known_positive_recall_at_{k}"] = (
                sum(s.recall.get(k, 0.0) for s in self.per_query.values()) / n
            )
        out["known_positive_hit_rate"] = (
            sum(1 for s in self.per_query.values() if s.first_rank is not None) / n
        )
        return out


def score_cohort(
    rankings: dict[str, list[str]],
    evidence: dict[str, list[str]],
    *,
    failures: dict[str, str] | None = None,
) -> CohortScore:
    result = CohortScore(failed=dict(failures or {}))
    for query_id, ranked in rankings.items():
        if query_id in result.failed:
            continue
        scored = score_query(ranked, evidence.get(query_id) or [])
        if scored is None:
            result.unevidenced += 1
            continue
        scored.query_id = query_id
        result.per_query[query_id] = scored
    return result


def compare(
    metric: str,
    baseline: CohortScore,
    treatment: CohortScore,
) -> dict[str, Any]:
    both = sorted(set(baseline.per_query) & set(treatment.per_query))
    reasons: dict[str, int] = {}
    for query_id in set(baseline.per_query) | set(treatment.per_query):
        if query_id in both:
            continue
        in_baseline = query_id in baseline.per_query
        reasons["missing_from_treatment" if in_baseline else "missing_from_baseline"] = (
            reasons.get("missing_from_treatment" if in_baseline else "missing_from_baseline", 0) + 1
        )

    def value(score: QueryScore) -> float:
        if metric == "known_positive_reciprocal_rank":
            return score.reciprocal_rank
        if metric.startswith("known_positive_recall_at_"):
            return score.recall.get(int(metric.rsplit("_", 1)[1]), 0.0)
        if metric == "known_positive_hit_rate":
            return 1.0 if score.first_rank is not None else 0.0
        return 0.0

    improved = regressed = unchanged = 0
    base_sum = treat_sum = 0.0
    for query_id in both:
        before = value(baseline.per_query[query_id])
        after = value(treatment.per_query[query_id])
        base_sum += before
        treat_sum += after
        if after > before:
            improved += 1
        elif after < before:
            regressed += 1
        else:
            unchanged += 1

    n = len(both)
    base_mean = base_sum / n if n else 0.0
    treat_mean = treat_sum / n if n else 0.0
    return {
        "metric": metric,
        "baseline_value": base_mean,
        "treatment_value": treat_mean,
        "delta": treat_mean - base_mean,
        "paired_queries": n,
        "improved_queries": improved,
        "regressed_queries": regressed,
        "unchanged_queries": unchanged,
        "excluded_queries": sum(reasons.values()),
        "exclusion_reasons": reasons,
    }
