from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from pheasant.persistence import workspace_rls, workspace_scope
from pheasant.persistence.backends import PostgresBackend
from pheasant.persistence.state_store import StateStore
from pheasant.search import widening
from pheasant.search.hybrid import HybridSearch
from pheasant.search.text_store import SearchStore
from pheasant.search.vector_store import NumpyVectorStore, VectorSearcher

NOW = "2026-12-26T00:00:00Z"
SIZE = 400
MINE = {row for row in range(SIZE) if row % 25 == 24}


class Asked:
    fingerprint = "asked"
    dimensions = 2

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] for _ in texts]


def _direction(row: int) -> list[float]:
    angle = row / SIZE
    return [float(np.cos(angle)), float(np.sin(angle))]


@pytest.fixture
def search(fresh_database, tmp_path) -> Iterator[Any]:
    workspace_scope.configure("kb", enforced=False)
    store = StateStore(backend=PostgresBackend(fresh_database()), lexical_index="pg_textsearch")
    store.migrate()
    store.upsert_knowledge_base("kb", "kb", None, "t", NOW)
    store.upsert_source("notes", "kb", "notes", "folder", "/w", True, {})
    vectors = NumpyVectorStore(tmp_path)
    documents = []
    for row in range(SIZE):
        artifact = f"file:notes:d{row}.md:branch=main"
        acl = '{"allow": ["user:wide"%s], "public": false}' % (
            ', "user:narrow"' if row in MINE else ""
        )
        documents.append(
            (
                {
                    "id": artifact,
                    "source_id": "notes",
                    "type": "file",
                    "path": f"/w/d{row}.md",
                    "relative_path": f"d{row}.md",
                    "mime_type": "text/markdown",
                    "size_bytes": 1,
                    "sha256": str(row),
                    "mtime": 0.0,
                    "git_branch": None,
                    "git_commit": None,
                    "last_indexed_at": NOW,
                    "status": "indexed",
                    "acl": acl,
                },
                [
                    {
                        "id": f"{artifact}#chunk=0",
                        "artifact_id": artifact,
                        "source_id": "notes",
                        "chunk_index": 0,
                        "heading_path": "",
                        "start_line": 1,
                        "end_line": 1,
                        "text": "owl " * (1 + (SIZE - row) // 40) + f"barn n{row}",
                        "text_hash": str(row),
                        "summary": "",
                        "token_estimate": 4,
                    }
                ],
            )
        )
    store.replace_documents(documents, fresh=True)
    vectors.upsert(
        [chunks[0]["id"] for _artifact, chunks in documents],
        [_direction(row) for row in range(SIZE)],
        [{"source_id": "notes", "artifact_id": artifact["id"]} for artifact, _ in documents],
    )
    searcher = VectorSearcher(Asked(), vectors, store)  # type: ignore[arg-type]
    yield HybridSearch(SearchStore(store), searcher)
    store.close()


def _ask(search: Any, person: str, mode: str, **options: Any) -> list[int]:
    security = SimpleNamespace(acl_enforced=True, default_visibility="private", groups={}, idp=None)
    found = search.search_context(
        "kb",
        "owl barn",
        mode=mode,
        max_results=10,
        principal=f"user:{person}",
        security=security,
        **options,
    )
    return [int(hit["relative_path"][1:-3]) for hit in found["results"]]


def test_a_person_who_may_open_little_still_gets_their_best_ten(search) -> None:
    assert _ask(search, "narrow", "vector") == sorted(MINE)[:10]
    assert _ask(search, "wide", "vector") == list(range(10))
    for mode in ("text", "hybrid"):
        found = _ask(search, "narrow", mode)
        assert len(found) == 10 and set(found) <= MINE
    assert _ask(search, "nobody", "hybrid") == []


def test_leftover_vectors_of_removed_documents_do_not_end_the_search_early(search) -> None:
    gone = [f"file:notes:d{row}.md:branch=main#chunk=0" for row in range(0, 30, 2)]
    marks = ",".join("?" for _ in gone)
    state = search.store.state
    state.execute(f"DELETE FROM chunks_fts WHERE chunk_id IN ({marks})", tuple(gone))
    state.execute(f"DELETE FROM chunks WHERE id IN ({marks})", tuple(gone))
    left = sorted(MINE - set(range(0, 30, 2)))
    assert _ask(search, "narrow", "vector") == left[:10]


def test_text_of_a_document_the_person_may_not_open_is_not_loaded(search, monkeypatch) -> None:
    state, asked = search.store.state, []
    rows = state.rows

    def watched(sql: str, params: tuple = ()) -> Any:
        found = rows(sql, params)
        if "chunks.text" in sql:
            asked.append({row["artifact_id"] for row in found})
        return found

    monkeypatch.setattr(state, "rows", watched)
    _ask(search, "narrow", "vector")
    mine = {f"file:notes:d{row}.md:branch=main" for row in MINE}
    assert len(asked) > 1
    assert all(seen <= mine for seen in asked[1:])


def test_a_wider_fetch_that_fails_keeps_the_first_page() -> None:
    def broken(_reach: int) -> tuple[int, list[dict[str, Any]]]:
        raise RuntimeError("store unavailable")

    first = [{"id": "a"}]
    assert (
        widening.until_enough(
            broken, lambda found: found, first=first, came=30, reach=30, wanted=10
        )
        == first
    )


def test_widening_is_bounded() -> None:
    asked: list[int] = []

    def fetch(reach: int) -> tuple[int, list[dict[str, Any]]]:
        asked.append(reach)
        return reach, []

    widening.until_enough(fetch, lambda found: [], first=[], came=30, reach=30, wanted=10)
    assert asked == sorted(asked) and asked[-1] <= widening.CEILING
    assert len(asked) <= widening.ROUNDS


def test_a_companys_ranking_does_not_move_when_a_neighbour_grows(fresh_database) -> None:
    workspace_scope.configure("region-kb", enforced=True)
    store = StateStore(backend=PostgresBackend(fresh_database()), lexical_index="pg_textsearch")
    try:
        store.migrate()
        for company in ("small", "large"):
            store.execute(
                "INSERT INTO workspaces(workspace_id,name,status,is_default,created_at) "
                "VALUES(?,?,'active',0,?)",
                (company, company, NOW),
            )
            store.execute(
                "INSERT INTO knowledge_base_lifecycle(kb_id,kind,status,visibility,created_at,"
                "updated_at,workspace_id) VALUES(?,'pooled','active','everyone',?,?,?)",
                (company, NOW, NOW, company),
            )
            store.upsert_knowledge_base(company, company, None, "t", NOW)
            store.upsert_source(f"{company}~docs", company, "docs", "folder", "/w", True, {})
        workspace_rls.ensure_partitions(store)

        def add(company: str, start: int, texts: list[str]) -> None:
            for row, text in enumerate(texts, start):
                artifact = f"file:{company}~docs:d{row}.md:branch=main"
                store.replace_artifact_chunks(
                    {
                        "id": artifact,
                        "source_id": f"{company}~docs",
                        "type": "file",
                        "path": f"/w/d{row}.md",
                        "relative_path": f"d{row}.md",
                        "mime_type": "text/markdown",
                        "size_bytes": 1,
                        "sha256": f"{company}{row}",
                        "mtime": 0.0,
                        "git_branch": None,
                        "git_commit": None,
                        "last_indexed_at": NOW,
                        "status": "indexed",
                    },
                    [
                        {
                            "id": f"{artifact}#chunk=0",
                            "artifact_id": artifact,
                            "source_id": f"{company}~docs",
                            "chunk_index": 0,
                            "heading_path": "",
                            "start_line": 1,
                            "end_line": 1,
                            "text": text,
                            "text_hash": f"{company}{row}",
                            "summary": "",
                            "token_estimate": 4,
                        }
                    ],
                )

        add("small", 0, ["owl owl barn", "owl mice mice", "barn roof hay", "owl hay", "mice hay"])

        def ranked() -> list[tuple[str, float]]:
            with workspace_scope.bind("small"):
                found = SearchStore(store).search("owl hay", max_results=10)
            return [(hit["relative_path"], round(hit["score"], 9)) for hit in found]

        before = ranked()
        assert len(before) == 4
        add("large", 0, [f"owl owl owl hay storm {row}" for row in range(120)])
        assert ranked() == before
    finally:
        store.close()
        workspace_scope.configure("kb", enforced=False)
