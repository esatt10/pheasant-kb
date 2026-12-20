from __future__ import annotations

from typing import Any

import pytest

from pheasant.search.hybrid import HybridSearch
from pheasant.search.ranking import RankingParameters
from pheasant.search.text_store import SearchStore
from pheasant.tuning import refusion
from tests.conftest import run_sync

QUERIES = (
    "sync engine",
    "how does indexing work",
    "readme",
    "search context provenance",
    "configuration",
)


def _searcher(engine: Any, ranking: RankingParameters | None = None) -> HybridSearch:
    return HybridSearch(
        SearchStore(engine.state, ranking=ranking),
        vector=engine.vector_searcher(),
        node_index=getattr(engine, "node_index", None),
    )


@pytest.fixture()
def indexed(loaded_config: Any, sync_engine: Any) -> Any:
    run_sync(sync_engine, source_name="pheasant-repo", mode="full")
    return sync_engine


def test_explain_is_absent_unless_asked_for(indexed: Any, loaded_config: Any) -> None:
    searcher = _searcher(indexed)
    plain = searcher.search_context(loaded_config.knowledge_base_id, "sync engine")
    assert "stages" not in plain

    explained = searcher.search_context(
        loaded_config.knowledge_base_id, "sync engine", explain=True
    )
    assert "stages" in explained
    assert [item["node_id"] for item in explained["results"]] == [
        item["node_id"] for item in plain["results"]
    ]


@pytest.mark.parametrize("query", QUERIES)
def test_refusion_reproduces_the_served_order_exactly(
    indexed: Any, loaded_config: Any, query: str
) -> None:
    searcher = _searcher(indexed)
    payload = searcher.search_context(
        loaded_config.knowledge_base_id, query, max_results=10, explain=True
    )
    stages = payload["stages"]
    if not payload["results"]:
        pytest.skip(f"corpus returned nothing for {query!r}")

    ok, reason = refusion.verify_equivalence(stages, searcher.ranking_parameters())
    assert ok, reason

    served = [item["node_id"] for item in payload["results"]]
    computed = refusion.refuse(
        stages["fusion_input"], stages["max_results"], searcher.ranking_parameters()
    )
    assert computed == served


def test_refusion_matches_a_real_search_under_changed_parameters(
    indexed: Any, loaded_config: Any
) -> None:
    baseline = _searcher(indexed)
    payload = baseline.search_context(
        loaded_config.knowledge_base_id, "sync engine", max_results=10, explain=True
    )
    if len(payload["results"]) < 2:
        pytest.skip("need at least two results to tell orderings apart")

    for point in (
        RankingParameters(rrf_k=5.0),
        RankingParameters(rrf_k=200.0),
        RankingParameters(text_arm_weight=3.0, graph_arm_weight=0.0),
        RankingParameters(vector_arm_weight=0.0),
    ):
        predicted = refusion.refuse(
            payload["stages"]["fusion_input"], payload["stages"]["max_results"], point
        )
        actual = _searcher(indexed, ranking=point).search_context(
            loaded_config.knowledge_base_id, "sync engine", max_results=10
        )
        assert predicted == [item["node_id"] for item in actual["results"]], (
            f"re-fusion mispredicted the ranking under {point.values()}"
        )


def test_refusion_refuses_a_capture_it_cannot_reproduce() -> None:
    assert not refusion.refusable({})
    assert not refusion.refusable({"fusion_input": {}, "max_results": 10})
    assert not refusion.refusable({"fusion_input": {"text": [["a", "a", "chunk"]]}})
    assert not refusion.refusable(
        {
            "fusion_input": {"text": [["a", "a", "chunk"]]},
            "max_results": 10,
            "fusion_input_truncated": True,
        }
    )
    ok, reason = refusion.verify_equivalence({}, RankingParameters())
    assert not ok and reason


def test_arm_weight_of_zero_removes_an_arm_from_the_merge() -> None:
    fusion_input = {
        "text": [["c1", "n1", "chunk"]],
        "vector": [["c2", "n2", "chunk"]],
        "graph": [],
    }
    both = refusion.refuse(fusion_input, 10, RankingParameters())
    assert set(both) == {"n1", "n2"}

    text_only = refusion.refuse(fusion_input, 10, RankingParameters(vector_arm_weight=0.0))
    assert text_only[0] == "n1"


def test_neither_side_still_carries_its_own_merge_loop() -> None:
    import re
    from pathlib import Path

    from pheasant.search import fusion as fusion_module

    root = Path(fusion_module.__file__).resolve().parents[1]
    accumulation = re.compile(r"/\s*\(\s*(?:ranking\.)?rrf_k\s*\+")
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if path == Path(fusion_module.__file__).resolve():
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if accumulation.search(line):
                offenders.append(f"{path.relative_to(root)}:{number}: {line.strip()}")

    assert not offenders, (
        "reciprocal rank fusion is computed outside search/fusion.py:\n  "
        + "\n  ".join(offenders)
        + "\nBoth the query path and the re-fusion are entry points onto one loop; "
        "a third implementation is a third ranking this region can produce."
    )


def test_both_entry_points_agree_on_a_generated_merge() -> None:
    import random

    from pheasant.search.hybrid import _merge_rrf
    from pheasant.search.ranking import RankingParameters
    from pheasant.tuning.refusion import refuse

    rng = random.Random(20260904)
    for _ in range(25):
        arms: dict[str, list[dict]] = {}
        for arm in ("text", "vector", "graph"):
            arms[arm] = [
                {
                    "chunk_id": f"c{rng.randrange(12)}",
                    "node_id": f"n{rng.randrange(8)}",
                    "kind": rng.choice(["chunk", "node", "relationship"]),
                }
                for _ in range(rng.randrange(0, 7))
            ]
        ranking = RankingParameters(
            rrf_k=rng.choice([10.0, 60.0, 200.0]),
            text_arm_weight=rng.choice([0.0, 1.0, 2.0]),
            vector_arm_weight=rng.choice([0.0, 1.0, 2.0]),
            graph_arm_weight=rng.choice([0.0, 1.0, 2.0]),
        )
        limit = rng.randrange(1, 8)

        collected: dict = {}
        served = _merge_rrf(
            [dict(item) for item in arms["text"]],
            [dict(item) for item in arms["vector"]],
            [dict(item) for item in arms["graph"]],
            limit,
            ranking,
            collect=collected,
        )
        recomputed = refuse(collected["fusion_input"], limit, ranking)
        assert [str(item.get("node_id") or "") for item in served] == recomputed
