from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from pheasant.persistence.state_store import StateStore

DSN = os.environ.get("PHEASANT_TEST_POSTGRES_DSN", "").strip()

postgres = pytest.mark.skipif(
    not DSN,
    reason="set PHEASANT_TEST_POSTGRES_DSN to a throwaway database to run the Postgres half",
)


def _store(kind: str, tmp_path: Path, *, pool_size: int = 2) -> StateStore:
    from pheasant.persistence.backends import PostgresBackend

    store = StateStore(
        backend=PostgresBackend(os.environ["PHEASANT_DATABASE_URL"], pool_size=pool_size)
    )
    store.migrate()
    store.upsert_knowledge_base("kb", "kb", None, "hash", "now")
    store.upsert_source("docs", "kb", "docs", "markdown_folder", "/docs", True, {})
    return store


BACKENDS = ["postgres"]

ARTIFACT_ID = "file:docs:guide/setup.md:branch=main"


def _artifact() -> dict[str, Any]:
    return {
        "id": ARTIFACT_ID,
        "source_id": "docs",
        "type": "markdown",
        "path": "/docs/guide/setup.md",
        "relative_path": "guide/setup.md",
        "mime_type": "text/markdown",
        "size_bytes": 10,
        "sha256": "a" * 64,
        "mtime": 0.0,
        "git_branch": None,
        "git_commit": None,
        "last_indexed_at": "now",
        "status": "indexed",
    }


def _chunks(count: int, generation: str) -> list[dict[str, Any]]:
    return [
        {
            "id": f"chunk:docs:guide/setup.md:sha256={generation}{index}:chunk={index:04d}",
            "artifact_id": ARTIFACT_ID,
            "source_id": "docs",
            "chunk_index": index,
            "heading_path": f"Setup > Step {index}" if index else None,
            "start_line": index * 10,
            "end_line": index * 10 + 9,
            "text": f"step {index} of the {generation} setup",
            "text_hash": f"{generation}{index}",
            "summary": f"step {index}",
            "token_estimate": 7,
        }
        for index in range(count)
    ]


def _term(node: str, term: str) -> dict[str, Any]:
    return {
        "node_id": node,
        "node_type": "entity",
        "term": term,
        "normalized_term": term.lower(),
        "weight": 2.0,
        "metadata": {"from": "test"},
    }


def _symbol(name: str) -> dict[str, Any]:
    return {
        "id": f"{ARTIFACT_ID}:symbol:{name}",
        "artifact_id": ARTIFACT_ID,
        "source_id": "docs",
        "language": "python",
        "symbol_type": "function",
        "name": name,
        "qualified_name": f"setup.{name}",
        "start_line": 1,
        "end_line": 2,
        "signature": f"def {name}()",
        "docstring_summary": "",
    }


@pytest.mark.parametrize("kind", BACKENDS)
def test_a_replace_writes_exactly_the_rows_it_always_did(kind: str, tmp_path: Path) -> None:
    store = _store(kind, tmp_path)
    try:
        store.replace_artifact_chunks(_artifact(), _chunks(3, "old"))
        store.replace_artifact_chunks(_artifact(), _chunks(2, "new"))

        chunks = store.rows(
            "SELECT id, chunk_index, heading_path, text FROM chunks "
            "WHERE artifact_id=? ORDER BY chunk_index",
            (ARTIFACT_ID,),
        )
        assert [dict(row) for row in chunks] == [
            {
                "id": "chunk:docs:guide/setup.md:sha256=new0:chunk=0000",
                "chunk_index": 0,
                "heading_path": None,
                "text": "step 0 of the new setup",
            },
            {
                "id": "chunk:docs:guide/setup.md:sha256=new1:chunk=0001",
                "chunk_index": 1,
                "heading_path": "Setup > Step 1",
                "text": "step 1 of the new setup",
            },
        ]
        fts = store.rows(
            "SELECT chunk_id, title, path, heading_path, text FROM chunks_fts "
            "WHERE artifact_id=? ORDER BY chunk_id",
            (ARTIFACT_ID,),
        )
        assert [dict(row) for row in fts] == [
            {
                "chunk_id": "chunk:docs:guide/setup.md:sha256=new0:chunk=0000",
                "title": "setup.md",
                "path": "guide/setup.md",
                "heading_path": "",
                "text": "step 0 of the new setup",
            },
            {
                "chunk_id": "chunk:docs:guide/setup.md:sha256=new1:chunk=0001",
                "title": "setup.md",
                "path": "guide/setup.md",
                "heading_path": "Setup > Step 1",
                "text": "step 1 of the new setup",
            },
        ]
    finally:
        store.close()


@pytest.mark.parametrize("kind", BACKENDS)
def test_enrichment_keeps_its_dedup_and_its_index_based_ids(kind: str, tmp_path: Path) -> None:
    store = _store(kind, tmp_path)
    try:
        store.replace_artifact_chunks(_artifact(), _chunks(1, "g"))
        terms = [_term("n1", "Alpha"), _term("n1", "ALPHA"), _term("n2", "Beta")]
        store.replace_artifact_enrichment(ARTIFACT_ID, "docs", terms, [_symbol("run")])
        store.replace_artifact_enrichment(
            ARTIFACT_ID, "docs", terms, [_symbol("run"), _symbol("stop")]
        )

        rows = store.rows(
            "SELECT id, node_id, term, normalized_term, weight, metadata_json "
            "FROM artifact_terms WHERE artifact_id=? ORDER BY id",
            (ARTIFACT_ID,),
        )
        assert [dict(row) for row in rows] == [
            {
                "id": f"{ARTIFACT_ID}:term:0000",
                "node_id": "n1",
                "term": "Alpha",
                "normalized_term": "alpha",
                "weight": 2.0,
                "metadata_json": '{"from": "test"}',
            },
            {
                "id": f"{ARTIFACT_ID}:term:0002",
                "node_id": "n2",
                "term": "Beta",
                "normalized_term": "beta",
                "weight": 2.0,
                "metadata_json": '{"from": "test"}',
            },
        ]
        symbols = store.rows(
            "SELECT name, qualified_name FROM symbols WHERE artifact_id=? ORDER BY name",
            (ARTIFACT_ID,),
        )
        assert [dict(row) for row in symbols] == [
            {"name": "run", "qualified_name": "setup.run"},
            {"name": "stop", "qualified_name": "setup.stop"},
        ]
    finally:
        store.close()


@pytest.mark.parametrize("kind", BACKENDS)
def test_an_artifact_with_no_chunks_or_enrichment_is_still_written(
    kind: str, tmp_path: Path
) -> None:
    store = _store(kind, tmp_path)
    try:
        store.replace_artifact_chunks(_artifact(), _chunks(2, "g"))
        store.replace_artifact_chunks(_artifact(), [])
        store.replace_artifact_enrichment(ARTIFACT_ID, "docs", [], [])
        assert [row["id"] for row in store.rows("SELECT id FROM artifacts")] == [ARTIFACT_ID]
        for table in ("chunks", "chunks_fts", "artifact_terms", "symbols"):
            count = store.rows(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]
            assert int(count) == 0, table
    finally:
        store.close()


@postgres
def test_a_standalone_read_leaves_the_write_path_transactional(tmp_path: Path) -> None:
    store = _store("postgres", tmp_path, pool_size=1)
    try:
        backend = store.backend
        assert store.rows("SELECT 1 AS one")[0]["one"] == 1
        assert backend._conn().autocommit is False
        backend.release()

        backend.execute(
            "INSERT INTO sync_fingerprints(scope, fingerprint, updated_at) VALUES(?,?,?)",
            ("probe", "uncommitted", "now"),
        )
        seen = store.rows("SELECT fingerprint FROM sync_fingerprints WHERE scope=?", ("probe",))
        assert [row["fingerprint"] for row in seen] == ["uncommitted"]
        backend._abort()
        assert (
            store.rows("SELECT fingerprint FROM sync_fingerprints WHERE scope=?", ("probe",)) == []
        )

        from pheasant.persistence import pg_driver

        with pytest.raises(pg_driver.ProgrammingError) as missing:
            store.rows("SELECT * FROM no_such_table")
        assert missing.value.sqlstate == "42P01"
        backend.execute(
            "INSERT INTO sync_fingerprints(scope, fingerprint, updated_at) VALUES(?,?,?)",
            ("probe", "kept", "now"),
        )
        backend.commit()
        assert [
            row["fingerprint"]
            for row in store.rows(
                "SELECT fingerprint FROM sync_fingerprints WHERE scope=?", ("probe",)
            )
        ] == ["kept"]
    finally:
        store.close()


@postgres
def test_a_standalone_read_sends_no_transaction_statements(tmp_path: Path) -> None:
    from pheasant.persistence import pg_driver

    store = _store("postgres", tmp_path)
    try:
        with pg_driver.connect(os.environ["PHEASANT_DATABASE_URL"], autocommit=True) as admin:
            try:
                admin.query("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
                admin.query("SELECT pg_stat_statements_reset()")
            except pg_driver.Error:
                pytest.skip("pg_stat_statements is not loaded on this server")
            for _ in range(20):
                store.rows("SELECT 7 AS standalone_read_probe")
            counts = {
                str(query).strip().upper(): int(calls)
                for query, calls in admin.query(
                    "SELECT query, calls FROM pg_stat_statements "
                    "WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())"
                ).fetchall()
            }
        assert counts.get("SELECT $1 AS STANDALONE_READ_PROBE") == 20
        assert "BEGIN" not in counts
        assert "ROLLBACK" not in counts
    finally:
        store.close()
