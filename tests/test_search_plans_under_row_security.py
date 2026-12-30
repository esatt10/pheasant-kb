from __future__ import annotations

import json
import time
from collections.abc import Iterator
from typing import Any

import pytest

from pheasant import request_budget
from pheasant.artifacts.policy import MemoryPolicy
from pheasant.persistence import label_index, prewarm, workspace_rls, workspace_scope
from pheasant.persistence.backends import PostgresBackend
from pheasant.persistence.graph_candidates import edge_types
from pheasant.persistence.graph_rows import GraphRowStore
from pheasant.persistence.state_store import StateStore
from pheasant.search import hybrid, pg_textsearch
from pheasant.search.hybrid import HybridSearch
from pheasant.search.node_index import NodeIndex
from pheasant.search.text_store import SearchStore
from pheasant.sync import index_builder
from pheasant.telemetry import metrics

ROWS = 2500
PRIVATE = 7
NOW = "2026-12-21T00:00:00Z"
DANA, EVE = "dana@example.com", "eve@example.com"


@pytest.fixture()
def store(fresh_database: Any) -> Iterator[StateStore]:
    workspace_scope.configure("region", enforced=True)
    state = StateStore(
        backend=PostgresBackend(fresh_database(), pool_size=2), lexical_index="pg_textsearch"
    )
    try:
        state.migrate()
        with workspace_scope.system():
            state.upsert_knowledge_base("region", "region", None, "test", NOW)
            for source in ("docs", "web"):
                state.upsert_source(source, "region", source, "folder", "/w", True, {})
            state.conn.execute(
                "INSERT INTO artifacts(id, source_id, type, path, relative_path, status, "
                "private_owner) SELECT 'a' || g, CASE g % 10 WHEN 0 THEN 'docs' ELSE 'web' END, "
                "'file', '/w/' || g, 'd' || (g % 3) || '/p' || g || '.md', 'indexed', "
                "CASE WHEN g <= ? THEN ? END FROM generate_series(1, ?) g",
                (PRIVATE, DANA, ROWS),
            )
            state.conn.execute(
                "INSERT INTO chunks(id, artifact_id, source_id, chunk_index, text, text_hash, "
                "private_owner) SELECT 'c' || substr(id, 2), id, source_id, 0, 'orchard page ' "
                "|| substr(id, 2) || repeat(' notes about quince', 1 + length(id) % 3), 'h', "
                "private_owner FROM artifacts"
            )
            state.conn.execute(
                "INSERT INTO chunks_fts(chunk_id, source_id, artifact_id, title, path, text, "
                "private_owner) SELECT c.id, c.source_id, c.artifact_id, a.id || '.md', "
                "a.relative_path, c.text, c.private_owner FROM chunks c "
                "JOIN artifacts a ON a.id = c.artifact_id"
            )
            state.conn.execute(
                "INSERT INTO memory_records(record_id, artifact_id, source_id, scope, "
                "asserted_at) VALUES('r1', 'a20', 'docs', 'org', ?)",
                (NOW,),
            )
            state.conn.execute(
                "INSERT INTO graph_nodes(kb_id, node_id, type, source_id, attrs, digest) "
                "SELECT 'region', id, 'file', source_id, '{}', 'x' FROM artifacts"
            )
            state.conn.execute(
                "INSERT INTO graph_nodes_fts(node_id, source_id, body, private_owner) "
                "SELECT id, source_id, CASE WHEN substr(id, 2)::int % 1000 < 3 "
                "THEN 'kestrel ' ELSE 'heron ' END || id || repeat(' filler', 40), private_owner "
                "FROM artifacts"
            )
            state.conn.commit()
            state.conn.execute("ANALYZE")
            state.conn.commit()
        yield state
    finally:
        workspace_scope.configure("", enforced=False)
        state.close()


def _plans(store: StateStore, monkeypatch: pytest.MonkeyPatch, needle: str) -> list[str]:
    plans: list[str] = []
    rows = store.backend.rows

    def spy(sql: str, params: tuple[Any, ...] = ()) -> list[Any]:
        if needle in sql:
            found = rows("EXPLAIN (VERBOSE) " + sql, params)
            plans.append("\n".join(str(row["QUERY PLAN"]) for row in found))
        return rows(sql, params)

    monkeypatch.setattr(store.backend, "rows", spy)
    return plans


SCOPES: dict[str, dict[str, Any]] = {
    "plain": {},
    "source": {"source_name": "docs"},
    "memory": {"memory_policy": MemoryPolicy(), "memory_now": NOW},
    "nothing-passes": {
        "path_prefix": "nowhere",
        "memory_policy": MemoryPolicy(),
        "memory_now": NOW,
    },
}


def test_every_scan_reads_the_bm25_index_and_reuses_its_score(
    store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = _plans(store, monkeypatch, "::bm25query")
    partition = workspace_scope.partition_table("region")
    for name, scope in SCOPES.items():
        for bound in (workspace_scope.system(), workspace_scope.as_principal(DANA)):
            plans.clear()
            with bound:
                SearchStore(store).search("orchard quince", max_results=5, **scope)
            assert len(plans) == (3 if name == "nothing-passes" else 1)
            for plan in plans:
                assert f"Index Scan using {partition}" in plan, plan
                assert "bm25_get_current_score" in plan, plan
                assert f"Seq Scan on public.{partition}" not in plan, plan
                assert "Bitmap Heap Scan" not in plan, plan
                assert "Materialize" not in plan, plan


def test_a_scope_too_rare_to_scan_scores_a_bounded_number_of_rows(
    store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pg_textsearch, "_BM25_SCAN_CEILING", 100)
    monkeypatch.setattr(pg_textsearch, "_BM25_EXACT_CEILING", 40)
    seen: list[int] = []
    rows = store.backend.rows

    def spy(sql: str, params: tuple[Any, ...] = ()) -> list[Any]:
        found = rows(sql, params)
        if "admitted" in sql and found:
            seen.append(int(found[0]["scanned"]))
        return found

    monkeypatch.setattr(store.backend, "rows", spy)
    with workspace_scope.as_principal(EVE):
        found = SearchStore(store).search("orchard", max_results=30, path_prefix="d1")
        few = SearchStore(store).search("orchard", max_results=30, path_prefix="d1/p1000.md")
    assert seen == [40, 1]
    assert found and all(hit["relative_path"].startswith("d1/") for hit in found)
    assert [hit["relative_path"] for hit in few] == ["d1/p1000.md"]


def test_the_apps_own_role_loads_the_search_index_into_memory(store: StateStore) -> None:
    with workspace_scope.bind("region"):
        role = store.rows("SELECT rolsuper AS s FROM pg_roles WHERE rolname = current_role")
        warmed = prewarm.warm_search_relations(store)
        names = [name for name, size in prewarm._targets(store, ("chunks_fts",)) if size]
    assert not role[0]["s"], "the live app never runs as the database's owner"
    assert warmed["available"] is True and warmed["failed"] == [], warmed
    part = workspace_scope.partition_table("region")
    words = [name for name in names if name.endswith("_expr_idx")]
    assert names[: len(words)] == words, "BM25 indexes are read before anything else"
    assert any(name.startswith(part) for name in words) and part in names
    assert warmed["buffered_bytes"] > 0


def test_the_scan_never_reaches_another_persons_rows(store: StateStore) -> None:
    def ids(principal: str) -> set[str]:
        with workspace_scope.as_principal(principal):
            hits = SearchStore(store).search(
                "orchard", max_results=30, path_prefix="d1/p1.md"
            ) + SearchStore(store).search("p1 md", max_results=30)
        return {hit["chunk_id"] for hit in hits}

    assert "c1" in ids(DANA)
    assert "c1" not in ids(EVE)


def test_graph_candidates_read_the_full_text_index_and_read_ahead(
    store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, str]] = []
    rows = store.backend.rows

    def spy(sql: str, params: tuple[Any, ...] = ()) -> list[Any]:
        if "graph_nodes_fts, to_tsquery" in sql:
            plan = "\n".join(str(r["QUERY PLAN"]) for r in rows("EXPLAIN (VERBOSE) " + sql, params))
            ahead = rows("SELECT current_setting('effective_io_concurrency') AS n")[0]["n"]
            seen.append((plan, ahead))
        return rows(sql, params)

    monkeypatch.setattr(store.backend, "rows", spy)
    subquery, params = NodeIndex(store).candidate_query(["kestrel"])
    with workspace_scope.as_principal(EVE):
        found = GraphRowStore(store).nodes_matching("region", subquery, params)
    assert found and not {f"a{n}" for n in range(1, PRIVATE + 1)} & set(found)
    ((plan, ahead),) = seen
    assert "Bitmap Index Scan on idx_graph_nodes_fts_vector" in plan, plan
    assert "Bitmap Heap Scan on public.graph_nodes " in plan, plan
    assert "Index Scan using graph_nodes_pkey" not in plan, plan
    assert "Seq Scan" not in plan, plan
    assert int(ahead) > 1
    proof = store.rows(
        "SELECT bool_and(proleakproof) AS ok FROM pg_proc WHERE proname IN (?, ?)",
        ("ts_match_vq", "ts_match_qv"),
    )
    assert proof[0]["ok"] is True


def test_the_edge_vocabulary_seeks_each_type_instead_of_reading_every_edge(
    store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    with workspace_scope.system():
        store.conn.execute(
            "INSERT INTO graph_edges(kb_id, source, target, type, seq, source_id, attrs, digest) "
            "SELECT 'region', 'a' || g, 'a' || (g + 1), "
            "(ARRAY['calls', 'imports', 'mentions'])[1 + g % 3], 0, 'docs', '{}', 'x' "
            "FROM generate_series(1, 3000) g"
        )
        store.conn.execute("ANALYZE graph_edges")
        store.conn.commit()
        pages = store.rows("SELECT pg_relation_size('graph_edges') / 8192 AS n")[0]["n"]
    assert index_builder.IndexBuilder(store).pass_once() == index_builder.DONE
    read: list[int] = []
    rows = store.backend.rows

    def spy(sql: str, params: tuple[Any, ...] = ()) -> list[Any]:
        if "FROM graph_edges" in sql:
            plan = rows("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql, params)[0]["QUERY PLAN"]
            top = (json.loads(plan) if isinstance(plan, str) else plan)[0]["Plan"]
            read.append(top["Shared Hit Blocks"] + top["Shared Read Blocks"])
        return rows(sql, params)

    monkeypatch.setattr(store.backend, "rows", spy)
    with workspace_scope.as_principal(EVE):
        assert edge_types(GraphRowStore(store), "region") == ("calls", "imports", "mentions")
    assert len(read) == 1 and read[0] < pages / 2, (read, pages)


def _hybrid(store: StateStore, monkeypatch: pytest.MonkeyPatch, seconds: float) -> HybridSearch:
    def slow(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        store.rows("SELECT pg_sleep(?)", (seconds,))
        return [{"kind": "node", "node_id": "a20", "title": "a20", "score": 1.0}]

    monkeypatch.setattr(hybrid, "search_graph", slow)
    search = HybridSearch(SearchStore(store))
    search.graph_arm_seconds = 0.5
    return search


def test_a_slow_graph_arm_is_skipped_and_said_so(
    store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    metrics.register_default_metrics("test")
    counter = ("pheasant_retrieval_arm_total", {"arm": "graph", "outcome": "skipped"})
    before = metrics.REGISTRY.value(counter[0], **counter[1]) or 0.0
    search = _hybrid(store, monkeypatch, 60.0)
    alone = search.search_context("region", "orchard quince", "text", 5)
    began = time.monotonic()
    found = search.search_context("region", "orchard quince", "hybrid", 5, graph=object())
    assert time.monotonic() - began < 30
    assert found["arms_skipped"] == ["graph"] and "arm_failures" not in found
    assert [r["chunk_id"] for r in found["results"]] == [r["chunk_id"] for r in alone["results"]]
    assert metrics.REGISTRY.value(counter[0], **counter[1]) == before + 1


def test_a_graph_search_on_its_own_and_a_spent_request_are_not_a_skip(
    store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    search = _hybrid(store, monkeypatch, 1.0)
    alone = search.search_context("region", "orchard", "graph", 5, graph=object())
    assert [r["node_id"] for r in alone["results"]] == ["a20"] and "arms_skipped" not in alone
    search.graph_arm_seconds = 60.0
    with (
        request_budget.activate(time.monotonic() + 0.5),
        pytest.raises(request_budget.DeadlineExceeded),
    ):
        search.search_context("region", "orchard", "hybrid", 5, graph=object())


def test_an_older_policy_is_rewritten_and_admits_the_same_rows(store: StateStore) -> None:
    older = "current_setting('pheasant.workspace_id', true) IN ('*', workspace_id)"
    with workspace_scope.system():
        store.conn.execute(
            f"ALTER POLICY {workspace_rls.POLICY} ON chunks USING ({older}) WITH CHECK ({older})"
        )
        store.conn.commit()
        workspace_rls.migrate(store)
        quals = store.rows(
            "SELECT DISTINCT qual, with_check FROM pg_policies WHERE policyname = ?",
            (workspace_rls.POLICY,),
        )
    assert len(quals) == 1 and "CASE" in quals[0]["qual"] and "CASE" in quals[0]["with_check"]
    counts = {}
    for scope in ("region", "other", workspace_scope.NONE, workspace_scope.ALL):
        with workspace_scope.bind(scope), workspace_scope.as_principal(EVE):
            counts[scope] = store.rows("SELECT count(*) AS n FROM chunks")[0]["n"]
    assert counts == {"region": ROWS - PRIVATE, "other": 0, "": 0, "*": ROWS - PRIVATE}


LABELS = (
    "Bilge-Pump manual",
    "bilge_pump()",
    "Pumpkin AI notes",
    "a.i",
    "ÉCLAIR pump",
    "o'brien \\ 'pump'",
    "x",
    "",
    "Seal " + "kit " * 700,
)
ASKED = (
    ["pump"],
    ["ump"],
    ["ai"],
    ["bilge_pump"],
    ["bilge", "seal"],
    ["kit"],
    ["a_i"],
    ["clair"],
    ["é"],
    ["xx"],
    ["quince"],
    ["calls"],
    ["page 1"],
)


def _labelled(store: StateStore) -> None:
    with workspace_scope.system():
        store.conn.execute("UPDATE graph_nodes SET label = 'page ' || node_id")
        for at, label in enumerate(LABELS):
            store.conn.execute(
                "UPDATE graph_nodes SET label=?, private_owner=? WHERE node_id=?",
                (label, DANA if at % 2 else None, f"a{at + 1}"),
            )
        store.conn.execute(
            "INSERT INTO graph_edges(kb_id, source, target, type, seq, source_id, attrs, digest, "
            "private_owner) SELECT 'region', 'a' || g, 'a' || (g + 1), "
            "(ARRAY['calls', 'imports', 'refers_to'])[1 + g % 3], 0, "
            "CASE g % 10 WHEN 0 THEN 'docs' ELSE 'web' END, '{}', 'x', "
            "CASE WHEN g = 4 THEN ? END FROM generate_series(1, 2400) g",
            (DANA,),
        )
        store.conn.commit()


def test_relationships_are_found_through_the_label_index_and_are_the_same_ones(
    store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _labelled(store)

    def everything() -> list[Any]:
        rows = GraphRowStore(store)
        found = []
        for who in (DANA, EVE):
            with workspace_scope.as_principal(who):
                for tokens in ASKED:
                    for source in (None, "docs", ["web", "docs"], []):
                        found.append(list(rows.candidate_edges("region", tokens, source)))
                for tokens in (["page"], ["calls", "page"], ["pump", "a1"]):
                    found.append(list(rows.candidate_edges("region", tokens, None, 40)))
        return found

    assert not label_index.usable(GraphRowStore(store))
    before = everything()
    assert sum(1 for one in before if one) > 30
    assert index_builder.IndexBuilder(store).pass_once() == index_builder.DONE
    assert label_index.usable(GraphRowStore(store))
    assert everything() == before
    monkeypatch.setattr(label_index, "SMALL_SCOPE_EDGES", 0)
    assert everything() == before
    monkeypatch.undo()

    plans = _plans(store, monkeypatch, label_index.FUNCTION + "(n.label)")
    with workspace_scope.as_principal(EVE):
        assert list(GraphRowStore(store).candidate_edges("region", ["bilge_pump", "ai"]))
    assert len(plans) == 1
    assert label_index.LABEL_INDEX in plans[0] and "Seq Scan" not in plans[0], plans[0]
    plans = _plans(store, monkeypatch, "SELECT DISTINCT e.*")
    with workspace_scope.as_principal(EVE):
        list(GraphRowStore(store).candidate_edges("region", ["pump"], ["docs"]))
    assert len(plans) == 1 and "Seq Scan" not in plans[0], plans


def test_labels_are_read_as_before_until_the_index_can_be_used(store: StateStore) -> None:
    _labelled(store)
    assert index_builder.IndexBuilder(store).pass_once() == index_builder.DONE
    with workspace_scope.system():
        store.conn.execute(f"ALTER FUNCTION {label_index.FUNCTION}(text) NOT LEAKPROOF")
        store.conn.commit()
    rows = GraphRowStore(store)
    assert not label_index.usable(rows)
    with workspace_scope.as_principal(EVE):
        assert list(rows.candidate_edges("region", ["pump"]))
    with workspace_scope.system():
        label_index.install(store)
    assert label_index.usable(GraphRowStore(store))
