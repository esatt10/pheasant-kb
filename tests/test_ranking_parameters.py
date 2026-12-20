from __future__ import annotations

from typing import Any

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.search import ranking
from pheasant.search.ranking import (
    BOUNDS,
    DEFAULT_RANKING,
    PARAMETER_STAGES,
    RankingParameters,
    RankingResolver,
)
from pheasant.search.text_store import _structural_prior_sql


def test_the_default_bm25_weights_are_the_measured_constants() -> None:
    assert DEFAULT_RANKING.bm25_weights == "0.0, 0.0, 0.0, 8.0, 3.0, 2.0, 1.0"


def test_the_default_ts_rank_weights_are_the_measured_constants() -> None:
    assert DEFAULT_RANKING.ts_rank_weights == "0.125, 0.25, 0.375, 1.0"


def test_the_default_structural_prior_renders_the_constants_it_replaced() -> None:
    sql = _structural_prior_sql(DEFAULT_RANKING)
    assert "+ 0.05 * (length(artifacts.relative_path)" in sql
    assert "THEN 0.6 ELSE 0.0 END" in sql
    assert "THEN 0.3 ELSE 0.0 END" in sql


def test_ts_rank_weights_stay_in_range_when_a_weight_exceeds_the_title() -> None:
    point = RankingParameters(title_weight=2.0, path_weight=16.0)
    values = [float(part) for part in point.ts_rank_weights.split(", ")]
    assert all(0.0 <= value <= 1.0 for value in values), point.ts_rank_weights
    assert max(values) == 1.0


@pytest.mark.parametrize("name", sorted(PARAMETER_STAGES))
def test_every_parameter_declares_a_stage_a_bound_and_a_config_field(name: str) -> None:
    assert name in BOUNDS
    assert hasattr(PheasantConfig().search.ranking, name)
    assert name in DEFAULT_RANKING.values()


def test_the_config_defaults_equal_the_module_defaults() -> None:
    from_config = RankingParameters.from_config(PheasantConfig())
    assert from_config.values() == DEFAULT_RANKING.values()


def test_an_overlay_is_clamped_rather_than_trusted() -> None:
    point = DEFAULT_RANKING.with_overlay(
        {"prior_floor": 0.0, "rrf_k": -5.0, "title_weight": 10_000.0},
        provenance="bundle",
    )
    assert point.prior_floor == BOUNDS["prior_floor"][0]
    assert point.rrf_k == BOUNDS["rrf_k"][0]
    assert point.title_weight == BOUNDS["title_weight"][1]


def test_an_overlay_ignores_names_it_does_not_know() -> None:
    point = DEFAULT_RANKING.with_overlay(
        {"rrf_k": 30.0, "a_parameter_from_the_future": 1.0}, provenance="bundle"
    )
    assert point.rrf_k == 30.0
    assert point.values() == {**DEFAULT_RANKING.values(), "rrf_k": 30.0}


def test_an_overlay_ignores_a_value_that_is_not_a_number() -> None:
    point = DEFAULT_RANKING.with_overlay({"rrf_k": "sixty"}, provenance="bundle")
    assert point.rrf_k == DEFAULT_RANKING.rrf_k


def test_the_resolver_degrades_to_config_when_the_plane_is_unreachable() -> None:
    class Broken:
        def rows(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("no such table: tuning_bundles")

    resolver = RankingResolver(base=DEFAULT_RANKING, state=Broken(), kb_id="kb")
    assert resolver.current().values() == DEFAULT_RANKING.values()
    assert resolver.current().provenance == "default"


def test_the_resolver_caches_and_can_be_invalidated() -> None:
    calls = {"n": 0}

    class Counting:
        def rows(self, *_args: Any, **_kwargs: Any) -> list[Any]:
            calls["n"] += 1
            return []

    resolver = RankingResolver(
        base=DEFAULT_RANKING, state=Counting(), kb_id="kb", ttl_seconds=1000.0
    )
    for _ in range(5):
        resolver.current()
    assert calls["n"] == 1

    resolver.invalidate()
    resolver.current()
    assert calls["n"] == 2


def test_rrf_k_of_zero_is_refused_by_the_bounds() -> None:
    assert BOUNDS["rrf_k"][0] >= 1.0
    assert ranking.clamp("rrf_k", 0.0) >= 1.0


def test_the_overfetch_is_computed_in_exactly_one_place() -> None:
    import re
    from pathlib import Path

    source_root = Path(ranking.__file__).resolve().parents[1]
    multiplier = re.compile(r"\b(?:max_results|fetch|limit|fetch_n)\s*\*\s*\d")
    offenders: list[str] = []
    for path in sorted(source_root.rglob("*.py")):
        if path.name == "ranking.py":
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if multiplier.search(line) and "noqa: overfetch" not in line:
                offenders.append(f"{path.relative_to(source_root)}:{number}: {line.strip()}")

    assert not offenders, (
        "a result count is multiplied by a literal outside ranking.py:\n  "
        + "\n  ".join(offenders)
        + "\nRoute it through RankingParameters.overfetch, or — if it is genuinely a "
        "different concern — give it its own named parameter and say so in the tuning "
        "glossary, because one name covering two behaviours is what this guard exists for."
    )


def test_overfetch_never_returns_fewer_than_asked() -> None:
    for factor in (0.0, 0.5, 1.0, 3.0, 10.0):
        parameters = ranking.RankingParameters(filter_overfetch=factor)
        assert parameters.overfetch(10, filtering=True) >= 10
    assert ranking.RankingParameters().overfetch(10, filtering=False) == 10


def test_the_tunable_parameter_reaches_criteria_filtering() -> None:
    small = ranking.RankingParameters(filter_overfetch=2.0)
    large = ranking.RankingParameters(filter_overfetch=8.0)
    assert small.overfetch(10, filtering=True) == 20
    assert large.overfetch(10, filtering=True) == 80


def test_the_stage_it_is_attributed_to_is_the_one_it_governs() -> None:
    assert ranking.PARAMETER_STAGES["filter_overfetch"] == "filters"
    assert ranking.BOUNDS["filter_overfetch"] == (1.0, 10.0)
    assert ranking.DEFAULT_FILTER_OVERFETCH == ranking.RankingParameters().filter_overfetch


def test_both_surfaces_over_fetch_by_the_configured_factor(loaded_config, tmp_path) -> None:
    from fastapi.testclient import TestClient

    from pheasant.api.app import create_app
    from pheasant.mcp_server.tools import PheasantTools
    from pheasant.search.hybrid import HybridSearch

    loaded_config.pheasant.workspace_root = tmp_path
    seen: list[int] = []
    real = HybridSearch.search_context

    def recording(self, kb, query, mode, max_results, *args, **kwargs):
        seen.append(max_results)
        return real(self, kb, query, mode, max_results, *args, **kwargs)

    criteria = {"query": "anything", "max_results": 5, "exclude_sources": ["noise"]}

    for factor, expected in ((2.0, 10), (6.0, 30)):
        loaded_config.search.ranking.filter_overfetch = factor

        seen.clear()
        client = TestClient(create_app(config=loaded_config))
        HybridSearch.search_context = recording
        try:
            assert client.post("/search", json=criteria).status_code == 200
            http_fetch = seen[-1]

            seen.clear()
            tools = PheasantTools(loaded_config)
            tools.search_context(
                loaded_config.knowledge_base_id,
                query="anything",
                max_results=5,
                exclude_sources=["noise"],
            )
            mcp_fetch = seen[-1]
        finally:
            HybridSearch.search_context = real

        assert http_fetch == expected, f"HTTP over-fetched {http_fetch}, expected {expected}"
        assert mcp_fetch == expected, f"MCP over-fetched {mcp_fetch}, expected {expected}"
