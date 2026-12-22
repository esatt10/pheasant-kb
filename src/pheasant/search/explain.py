from __future__ import annotations

from typing import Any, TypedDict


class QueryStage(TypedDict, total=False):
    text: str
    mode: str
    max_results: int
    fetch_n: int
    over_fetching: bool
    steering: dict[str, Any]


class FusionStage(TypedDict, total=False):
    ranked: list[str]
    scores: dict[str, float]
    contributors: dict[str, list[str]]
    rrf_k: float
    arm_weights: dict[str, float]


class StageBlock(TypedDict, total=False):
    parameters: dict[str, Any]
    query: QueryStage
    candidates: dict[str, list[str]]
    surviving: dict[str, list[str]]
    filters: dict[str, dict[str, list[str]]]
    paths: dict[str, str]
    arms_run: list[str]
    arms_failed: list[str]
    arms_skipped: list[str]
    fusion: FusionStage
    fusion_input: dict[str, list[list[str]]]
    fusion_input_truncated: bool
    max_results: int
    returned: list[str]


REQUIRED_KEYS: frozenset[str] = frozenset(
    {
        "parameters",
        "query",
        "candidates",
        "surviving",
        "filters",
        "paths",
        "arms_run",
        "arms_failed",
        "fusion",
        "returned",
    }
)

CONSUMED_KEYS: frozenset[str] = frozenset(
    {
        "candidates",
        "surviving",
        "filters",
        "fusion",
        "returned",
        "paths",
        "arms_run",
        "arms_failed",
        "max_results",
        "fusion_input",
        "fusion_input_truncated",
        "query",
        "parameters",
    }
)
