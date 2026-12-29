from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np

RESAMPLES = 2000


def ndcg(ranked: Sequence[str], relevant: dict[str, int], k: int = 10) -> float:
    gain = sum(
        (2 ** relevant.get(name, 0) - 1) / math.log2(rank + 2)
        for rank, name in enumerate(ranked[:k])
    )
    ideal = sum(
        (2**grade - 1) / math.log2(rank + 2)
        for rank, grade in enumerate(sorted(relevant.values(), reverse=True)[:k])
    )
    return gain / ideal if ideal else 0.0


def recall(ranked: Sequence[str], relevant: dict[str, int], k: int = 10) -> float:
    wanted = {name for name, grade in relevant.items() if grade > 0}
    return len(wanted & set(ranked[:k])) / len(wanted) if wanted else 0.0


def reciprocal_rank(ranked: Sequence[str], relevant: dict[str, int], k: int = 10) -> float:
    return next(
        (1 / (rank + 1) for rank, name in enumerate(ranked[:k]) if relevant.get(name, 0) > 0), 0.0
    )


def interval(values: Sequence[float], seed: int = 1) -> tuple[float, float]:
    sample = np.asarray(values, dtype=float)
    if not len(sample):
        return (0.0, 0.0)
    draw = np.random.default_rng(seed).integers(0, len(sample), (RESAMPLES, len(sample)))
    means = sample[draw].mean(axis=1)
    return (float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5)))


def paired(after: dict[str, float], before: dict[str, float]) -> dict[str, Any] | None:
    shared = sorted(set(after) & set(before))
    if not shared:
        return None
    differences = [after[name] - before[name] for name in shared]
    low, high = interval(differences)
    return {
        "difference": round(sum(differences) / len(differences), 4),
        "range": [round(low, 4), round(high, 4)],
        "questions": len(shared),
    }


def summarize(ranked: dict[str, Sequence[str]], relevant: dict[str, dict[str, int]]) -> dict:
    scores = {name: ndcg(ranked[name], relevant[name]) for name in ranked}
    count = max(1, len(scores))
    low, high = interval(list(scores.values()))
    return {
        "ndcg_at_10": round(sum(scores.values()) / count, 4),
        "range": [round(low, 4), round(high, 4)],
        "recall_at_10": round(sum(recall(ranked[n], relevant[n]) for n in ranked) / count, 4),
        "mrr_at_10": round(sum(reciprocal_rank(ranked[n], relevant[n]) for n in ranked) / count, 4),
        "found_nothing": sum(not names for names in ranked.values()),
    }
