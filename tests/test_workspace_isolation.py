from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from pheasant.persistence import workspace_rls, workspace_scope
from pheasant.persistence.backends import PostgresBackend
from pheasant.persistence.state_store import StateStore
from pheasant.search import pg_textsearch

REGION = "region-kb"
ACME = "acme-ws"
NOW = "2026-12-20T00:00:00Z"


def _artifact(source: str, name: str) -> dict[str, Any]:
    return {
        "id": f"file:{source}:{name}:branch=main",
        "source_id": source,
        "type": "file",
        "path": f"/w/{name}",
        "relative_path": name,
        "mime_type": "text/markdown",
        "size_bytes": 10,
        "sha256": f"sha-{source}-{name}",
        "mtime": 0.0,
        "git_branch": None,
        "git_commit": None,
        "last_indexed_at": NOW,
        "status": "indexed",
    }


def _chunk(artifact: dict[str, Any], index: int, text: str) -> dict[str, Any]:
    return {
        "id": f"{artifact['id']}#chunk={index}",
        "artifact_id": artifact["id"],
        "source_id": artifact["source_id"],
        "chunk_index": index,
        "heading_path": "",
        "start_line": 1,
        "end_line": 2,
        "text": text,
        "text_hash": f"h-{artifact['id']}-{index}",
        "summary": "",
        "token_estimate": 4,
    }


@pytest.fixture()
def region(fresh_database: Any) -> Iterator[StateStore]:
    workspace_scope.configure(REGION, enforced=True)
    store = StateStore(
        backend=PostgresBackend(fresh_database(), pool_size=2),
        lexical_index="pg_textsearch",
    )
    try:
        store.migrate()
        store.conn.execute(
            "INSERT INTO workspaces(workspace_id, name, status, is_default, created_at) "
            "VALUES(?,?,'active',0,?)",
            (ACME, "Acme Corp", NOW),
        )
        store.conn.execute(
            "INSERT INTO knowledge_base_lifecycle(kb_id, kind, status, visibility, created_at, "
            "updated_at, workspace_id) VALUES('acme','pooled','active','everyone',?,?,?)",
            (NOW, NOW, ACME),
        )
        store.conn.commit()
        workspace_rls.ensure_partitions(store)
        for kb, source in ((REGION, "handbook"), ("acme", "acme~docs")):
            store.upsert_knowledge_base(kb, kb, None, "test", NOW)
            store.upsert_source(source, kb, source, "folder", "/w", True, {})
            artifact = _artifact(source, "a.md")
            store.replace_artifact_chunks(
                artifact, [_chunk(artifact, 0, f"orchard {source} apples")]
            )
        yield store
    finally:
        workspace_scope.configure("", enforced=False)
        store.backend.close()


def _count(store: StateStore, table: str) -> int:
    return int(store.rows(f"SELECT count(*) AS n FROM {table}")[0]["n"])


def test_rows_carry_the_workspace_of_their_source(region: StateStore) -> None:
    rows = region.rows("SELECT source_id, workspace_id, kb_id FROM artifacts ORDER BY source_id")
    assert [(r["source_id"], r["workspace_id"], r["kb_id"]) for r in rows] == [
        ("acme~docs", ACME, "acme"),
        ("handbook", REGION, REGION),
    ]
    fts = region.rows("SELECT tableoid::regclass::text AS part, workspace_id FROM chunks_fts")
    assert {(r["part"], r["workspace_id"]) for r in fts} == {
        (workspace_scope.partition_table(ACME), ACME),
        (workspace_scope.partition_table(REGION), REGION),
    }


def test_a_request_with_no_workspace_reads_nothing(region: StateStore) -> None:
    with workspace_scope.bind(workspace_scope.NONE):
        assert region.rows("SELECT current_user AS u")[0]["u"] == workspace_scope.APP_ROLE
        for table in workspace_rls.policied_tables():
            assert _count(region, table) == 0, table


def test_a_workspace_reads_only_its_own_rows(region: StateStore) -> None:
    with workspace_scope.bind(ACME):
        assert {r["source_id"] for r in region.rows("SELECT source_id FROM chunks")} == {
            "acme~docs"
        }
        assert {r["name"] for r in region.rows("SELECT name FROM sources")} == {"acme~docs"}
        assert _count(region, "chunks_fts") == 1
    with workspace_scope.bind(REGION):
        assert {r["source_id"] for r in region.rows("SELECT source_id FROM artifacts")} == {
            "handbook"
        }
    assert _count(region, "artifacts") == 2


def test_a_workspace_cannot_write_into_another(region: StateStore) -> None:
    artifact = _artifact("handbook", "b.md")
    with workspace_scope.bind(ACME), pytest.raises(Exception, match="row-level security"):
        region.replace_artifact_chunks(artifact, [])
    assert not region.rows("SELECT 1 FROM artifacts WHERE id=?", (artifact["id"],))


def test_the_pool_and_a_region_without_row_security_read_everything(region: StateStore) -> None:
    assert _count(region, "chunks") == 2
    workspace_scope.configure(REGION, enforced=False)
    region.migrate()
    with workspace_scope.bind(workspace_scope.NONE):
        assert _count(region, "chunks") == 2
    assert workspace_rls.status(region)["policied"] == []


def test_the_migration_is_idempotent(region: StateStore) -> None:
    before = workspace_rls.status(region)
    region.migrate()
    region.migrate()
    assert workspace_rls.status(region) == before
    assert _count(region, "chunks_fts") == 2


def _bm25(store: StateStore) -> list[Any]:
    rows, _path = pg_textsearch.bm25_rows(
        store,
        "orchard",
        store.bm25_counts,
        prior_sql="1.0",
        prior_params=[],
        memory_join="",
        source_where="",
        source_params=[],
        joined_where="",
        joined_params=[],
        max_results=10,
    )
    return rows


def test_a_bound_text_search_reads_its_partition_with_its_own_statistics(
    region: StateStore,
) -> None:
    with workspace_scope.bind(ACME):
        alone = _bm25(region)[0]["rank_score"]
    artifact = _artifact("handbook", "more.md")
    region.replace_artifact_chunks(
        artifact,
        [_chunk(artifact, i, f"orchard orchard notes {i}") for i in range(6)],
    )
    with workspace_scope.bind(ACME):
        targets = pg_textsearch.scan_targets(region, region.bm25_counts)
        assert [table for table, _index in targets] == [workspace_scope.partition_table(ACME)]
        sql, params = pg_textsearch.pg_textsearch_sql(
            "orchard",
            region.bm25_counts,
            prior_sql="1.0",
            prior_params=[],
            memory_join="",
            filter_where="",
            filter_params=[],
            max_results=5,
            targets=targets,
        )
        assert f"FROM {targets[0][0]} AS chunks_fts" in sql and targets[0][1] in sql
        local = _bm25(region)
    assert [r["source_id"] for r in local] == ["acme~docs"]
    assert local[0]["rank_score"] == pytest.approx(alone)
    pooled = {r["chunk_id"]: r["rank_score"] for r in _bm25(region)}
    assert len(pooled) == 8
    assert pooled[local[0]["chunk_id"]] == pytest.approx(local[0]["rank_score"])


def test_a_signed_in_operator_creates_workspaces_at_the_same_time(
    region: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    from types import SimpleNamespace

    from pheasant.persistence import workspace_scope as scope
    from pheasant.services import fleet, workspaces

    monkeypatch.setattr(scope.REGION, "serving", True)
    monkeypatch.setattr(workspaces, "_require_operator", lambda context: None)
    monkeypatch.setattr(workspaces, "_audit", lambda *a, **k: None)
    monkeypatch.setattr(workspaces, "directory", lambda context, fresh=False: [])
    monkeypatch.setattr(workspaces, "describe", lambda context, name: {"workspace_id": name})
    monkeypatch.setattr(fleet, "record_placement", lambda *a, **k: None)
    context = SimpleNamespace(state=region, config=None)
    failures: list[BaseException] = []

    def create(name: str) -> None:
        try:
            with scope.as_principal("operator@example.test"):
                workspaces.create(context, name)
        except BaseException as exc:  # noqa: BLE001
            failures.append(exc)

    names = [f"team-{index}" for index in range(4)]
    threads = [threading.Thread(target=create, args=(name,)) for name in names]
    [thread.start() for thread in threads]
    [thread.join(60) for thread in threads]
    assert not failures, failures
    with scope.pool(), scope.system():
        tables = {str(row["t"]) for row in region.rows("SELECT relname AS t FROM pg_class")}
    assert {scope.partition_table(name) for name in names} <= tables
