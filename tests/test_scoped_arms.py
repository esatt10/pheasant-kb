from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.graph.sql import SqlGraph
from pheasant.search.criteria import source_admits, source_scope_sql
from pheasant.search.graph_search import search_graph
from pheasant.search.hybrid import HybridSearch
from pheasant.search.text_store import SearchStore
from pheasant.sync.engine import SyncEngine

BIG_FILES = 120
LIMIT = 10
SCOPE = ["alpha", "beta"]


def _write(folder: Path, name: str, text: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(text.encode("utf-8"))


def _corpus(root: Path) -> dict[str, Path]:
    big, alpha, beta = root / "big", root / "alpha", root / "beta"
    for i in range(BIG_FILES):
        _write(
            big,
            f"turbine{i:03d}.md",
            f"# Turbine rotor {i}\n\nTurbine rotor, turbine rotor, turbine rotor {i}.\n",
        )
    _write(
        alpha, "alpha_notes.md", "# Alpha notes\n\nA long note that names a turbine rotor once.\n"
    )
    _write(beta, "beta_notes.md", "# Beta notes\n\nA long note that names a turbine rotor once.\n")
    return {"big": big, "alpha": alpha, "beta": beta}


def _config(root: Path, folders: dict[str, Path]) -> PheasantConfig:
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "scoped",
                "defaults": "standalone",
                "state_path": str(root / "state"),
                "workspace_root": str(root),
                "exports_path": str(root / "exports"),
            },
            "storage": {
                "graph_snapshots": False,
                "backend": "postgres",
                "dsn_env": "PHEASANT_DATABASE_URL",
            },
            "sync": {"watcher": {"enabled": False}, "scheduler": {"enabled": False}},
            "sources": [
                {"name": name, "type": "markdown_folder", "path": str(path), "include": ["**/*.md"]}
                for name, path in folders.items()
            ],
        }
    )


@pytest.fixture()
def region(tmp_path: Path):
    folders = _corpus(tmp_path)
    engine = SyncEngine(_config(tmp_path, folders))
    for name in folders:
        engine.sync_source(name, "full")
    try:
        yield engine
    finally:
        engine.close()


def _sources(hits: list[dict[str, Any]]) -> set[str]:
    out = set()
    for hit in hits:
        provenance = hit.get("provenance") or {}
        out.add(str(provenance.get("source_id") or hit.get("source_id") or ""))
    return out


def _paths(hits: list[dict[str, Any]]) -> set[str]:
    return {str(hit.get("relative_path") or "") for hit in hits}


def test_the_scope_sql_spells_one_many_and_none() -> None:
    assert source_scope_sql("c", "a", None) == (" AND c = ?", ["a"])
    assert source_scope_sql("c", None, None) == ("", [])
    assert source_scope_sql("c", ["a", "b"], ["x"]) == (
        " AND c IN (?,?) AND c NOT IN (?)",
        ["a", "b", "x"],
    )
    assert source_scope_sql("c", [], None) == (" AND FALSE", [])
    assert source_admits(None, "z") and source_admits("a", "a") and not source_admits("a", "b")
    assert source_admits(["a", "b"], "b") and not source_admits(["a"], "b")
    assert not source_admits([], "a")


def test_the_text_arm_filters_inside_its_query(region) -> None:
    store = SearchStore(region.state)
    unscoped = store.search("turbine rotor", max_results=LIMIT)
    assert _sources(unscoped) == {"big"}, "the big source crowds the unscoped top-k"
    hits = store.search("turbine rotor", max_results=LIMIT, source_names=SCOPE)
    assert _sources(hits) == set(SCOPE)
    assert {"alpha_notes.md", "beta_notes.md"} <= _paths(hits)
    one = store.search("turbine rotor", max_results=LIMIT, source_name="alpha")
    assert _sources(one) == {"alpha"}
    assert store.search("turbine rotor", max_results=LIMIT, source_names=None) == unscoped


def test_the_graph_arm_filters_inside_its_query(region) -> None:
    graph = region.serving_graph()
    hits = search_graph(graph, "turbine", max_results=LIMIT, source_names=SCOPE)
    assert hits and _sources(hits) <= set(SCOPE)
    assert {"alpha", "beta"} <= _sources(hits)
    unscoped = search_graph(graph, "turbine", max_results=LIMIT)
    assert "big" in _sources(unscoped)
    one = search_graph(graph, "turbine", max_results=LIMIT, source_name="beta")
    assert one and _sources(one) == {"beta"}
    rows = SqlGraph(region.state, region.config.knowledge_base_id)
    stored = search_graph(
        rows, "turbine", max_results=LIMIT, source_names=SCOPE, node_index=region.node_index
    )
    assert stored and _sources(stored) <= set(SCOPE)


def test_hybrid_search_hands_the_list_to_every_arm(region) -> None:
    search = HybridSearch(SearchStore(region.state))
    graph = region.serving_graph()
    payload = search.search_context(
        region.config.knowledge_base_id,
        "turbine rotor",
        "hybrid",
        LIMIT,
        graph=graph,
        source_names=SCOPE,
    )
    hits = payload["results"]
    assert hits and _sources(hits) <= set(SCOPE)
    assert {"alpha_notes.md", "beta_notes.md"} <= _paths(hits)
    for mode in ("text", "graph"):
        scoped = search.search_context(
            region.config.knowledge_base_id,
            "turbine",
            mode,
            LIMIT,
            graph=graph,
            source_names=SCOPE,
        )["results"]
        assert scoped and _sources(scoped) <= set(SCOPE), mode


@pytest.mark.parametrize("mode", ["text", "hybrid"])
def test_an_answer_searches_only_the_sources_it_is_limited_to(region, mode: str) -> None:
    from pheasant.assistant.retrieval import PheasantRetriever

    engine = HybridSearch(SearchStore(region.state))
    common = {"search": engine, "knowledge_base": "scoped", "graph": None}
    limits = ({"source_names": SCOPE}, {"exclude_sources": ["big"]})
    for limit in limits:
        retriever = PheasantRetriever(**common, state=region.state, config=region.config, **limit)
        found = retriever.search("turbine rotor", mode=mode, limit=2)
        assert {passage.source_id for passage in found} == set(SCOPE), limit
