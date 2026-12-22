from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from pheasant.artifacts.policy import MemoryPolicy
from pheasant.persistence import workspace_rls, workspace_scope
from pheasant.persistence.backends import PostgresBackend
from pheasant.persistence.graph_rows import GraphRowStore
from pheasant.persistence.state_store import StateStore
from pheasant.search import pg_textsearch
from pheasant.search.node_index import NodeIndex
from pheasant.search.text_store import SearchStore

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


def test_the_scan_never_reaches_another_persons_rows(store: StateStore) -> None:
    def ids(principal: str) -> set[str]:
        with workspace_scope.as_principal(principal):
            hits = SearchStore(store).search(
                "orchard", max_results=30, path_prefix="d1/p1.md"
            ) + SearchStore(store).search("p1 md", max_results=30)
        return {hit["chunk_id"] for hit in hits}

    assert "c1" in ids(DANA)
    assert "c1" not in ids(EVE)


def test_graph_candidates_read_the_full_text_index(
    store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = _plans(store, monkeypatch, "graph_nodes_fts, to_tsquery")
    subquery, params = NodeIndex(store).candidate_query(["kestrel"])
    with workspace_scope.as_principal(EVE):
        found = GraphRowStore(store).nodes_matching("region", subquery, params)
    assert found and not {f"a{n}" for n in range(1, PRIVATE + 1)} & set(found)
    assert "Bitmap Index Scan on idx_graph_nodes_fts_vector" in plans[0], plans[0]
    assert "Seq Scan" not in plans[0], plans[0]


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
