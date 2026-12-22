from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest

from pheasant.persistence import private_scope, workspace_scope
from pheasant.persistence.backends import PostgresBackend
from pheasant.persistence.state_store import StateStore
from pheasant.search import pg_textsearch

UPLOADS = 10_000
SOURCE = "dana-captures~captures"
NOW = "2026-12-20T00:00:00Z"


@pytest.fixture()
def store(fresh_database: Any) -> Iterator[StateStore]:
    workspace_scope.configure("region-kb", enforced=True)
    state = StateStore(
        backend=PostgresBackend(fresh_database(), pool_size=2),
        lexical_index="pg_textsearch",
    )
    try:
        state.migrate()
        with workspace_scope.system():
            state.conn.execute(
                "INSERT INTO knowledge_base_lifecycle(kb_id, kind, status, visibility, owner, "
                "created_at, updated_at) VALUES('dana-captures','long','active','private',"
                "'dana@example.com',?,?)",
                (NOW, NOW),
            )
            state.conn.commit()
            state.upsert_knowledge_base("dana-captures", "dana-captures", None, "test", NOW)
            state.upsert_source(SOURCE, "dana-captures", SOURCE, "folder", "/w", True, {})
            state.conn.execute(
                "INSERT INTO artifacts(id, source_id, type, path, relative_path, size_bytes, "
                "sha256, status) SELECT 'file:' || ? || ':p' || g || '.md:branch=none', ?, "
                "'file', '/w/p' || g || '.md', 'p' || g || '.md', 40, 's' || g, 'indexed' "
                "FROM generate_series(1, ?) g",
                (SOURCE, SOURCE, UPLOADS),
            )
            state.conn.execute(
                "INSERT INTO chunks(id, artifact_id, source_id, chunk_index, text, text_hash) "
                "SELECT 'file:' || ? || ':p' || g || '.md:branch=none#chunk=0', "
                "'file:' || ? || ':p' || g || '.md:branch=none', ?, 0, "
                "'captured page ' || g || ' about quince orchards', 'h' || g "
                "FROM generate_series(1, ?) g",
                (SOURCE, SOURCE, SOURCE, UPLOADS),
            )
            state.conn.execute(
                "INSERT INTO chunks_fts(chunk_id, source_id, artifact_id, title, path, text) "
                "SELECT 'file:' || ? || ':p' || g || '.md:branch=none#chunk=0', ?, "
                "'file:' || ? || ':p' || g || '.md:branch=none', 'p' || g || '.md', "
                "'p' || g || '.md', 'captured page ' || g || ' about quince orchards' "
                "FROM generate_series(1, ?) g",
                (SOURCE, SOURCE, SOURCE, UPLOADS),
            )
            state.conn.commit()
        private_scope.invalidate()
        yield state
    finally:
        workspace_scope.configure("", enforced=False)
        state.backend.close()


def _bm25(store: StateStore) -> list[Any]:
    rows, _path = pg_textsearch.bm25_rows(
        store,
        "quince",
        store.bm25_counts,
        prior_sql="1.0",
        prior_params=[],
        memory_join="",
        source_where="",
        source_params=[],
        joined_where="",
        joined_params=[],
        max_results=5,
    )
    return rows


def test_sharing_ten_thousand_private_uploads_is_searchable_within_a_minute(
    store: StateStore,
) -> None:
    with workspace_scope.system():
        stamped = store.rows(
            "SELECT count(*) AS n FROM chunks_fts WHERE private_owner = 'dana@example.com'"
        )[0]["n"]
    assert int(stamped) == UPLOADS
    with workspace_scope.as_principal("eve@example.com"):
        assert _bm25(store) == []
    started = time.monotonic()
    with workspace_scope.system():
        store.conn.execute(
            "UPDATE knowledge_base_lifecycle SET visibility='everyone' WHERE kb_id='dana-captures'"
        )
        store.conn.commit()
    private_scope.invalidate()
    private_scope.restamp(store, source_ids=[SOURCE])
    with workspace_scope.as_principal("eve@example.com"):
        found = _bm25(store)
    elapsed = time.monotonic() - started
    assert found and all(r["source_id"] == SOURCE for r in found)
    assert elapsed < 60, elapsed
