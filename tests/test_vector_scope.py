"""A vector query scoped to some sources finds that scope's neighbours.

The arm used to take the whole table's top ``k x overfetch`` and drop what was
outside the request's sources afterwards, so a scope holding a sliver of the
table -- a pooled knowledge base -- usually got none of its own chunks back.
These hold the scoped answer equal to the exact top-k *within* the scope, on
every path a query can take, and the unscoped path unchanged.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from pheasant.config.vector_store import VectorStoreSettings
from pheasant.search.vector_scope import VectorScope
from pheasant.search.vector_store import NumpyVectorStore

DIM = 16


def _vectors(n: int, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    centers = rng.standard_normal((12, DIM))
    return centers[rng.integers(0, 12, n)] + 0.3 * rng.standard_normal((n, DIM))


def _source(i: int) -> str:
    # One chunk in a hundred belongs to the small source: the pooled case.
    return "kb~small" if i % 100 == 7 else "big"


def _rows(n: int) -> tuple[list[str], list[list[float]], list[dict]]:
    ids = [f"chunk:{i:05d}" for i in range(n)]
    payloads = [{"source_id": _source(i), "artifact_id": f"file:{i}"} for i in range(n)]
    return ids, _vectors(n).tolist(), payloads


def _exact_in(ids, vectors, payloads, query, k, scope: VectorScope) -> list[str]:
    matrix = np.asarray(vectors, dtype=np.float64)
    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
    q = np.asarray(query, dtype=np.float64)
    q /= np.linalg.norm(q)
    scores = matrix @ q
    order = [i for i in np.argsort(-scores) if scope.admits(payloads[i]["source_id"])]
    return [ids[i] for i in order[:k]]


QUERIES = _vectors(6, seed=7).tolist()
SMALL = VectorScope.from_criteria(source_name="kb~small")


def test_no_criteria_is_no_scope() -> None:
    assert VectorScope.from_criteria() is None
    assert VectorScope.from_criteria(source_names=[], exclude_sources=[]) is None


def test_a_scope_folds_the_criteria_as_the_text_arm_does() -> None:
    scope = VectorScope.from_criteria("a", ["a", "b"], ["b"])
    assert scope.include == {"a"} and scope.admits("a") and not scope.admits("b")
    assert VectorScope.from_criteria("a", ["b"]).empty
    only_out = VectorScope.from_criteria(exclude_sources=["x"])
    assert only_out.include is None and only_out.admits("y") and not only_out.admits("x")


def test_the_where_clause_quotes_what_it_names() -> None:
    scope = VectorScope.from_criteria(source_names=["it's", "b"], exclude_sources=["c"])
    where = scope.where()
    assert "'it''s'" in where and "'b'" in where and "NOT IN ('c')" in where
    assert VectorScope.from_criteria(exclude_sources=["c"]).where() == "source_id NOT IN ('c')"


def test_the_numpy_store_answers_the_exact_top_k_inside_the_scope(tmp_path: Path) -> None:
    ids, vectors, payloads = _rows(2000)
    store = NumpyVectorStore(tmp_path / "v")
    store.upsert(ids, vectors, payloads)
    for query in QUERIES:
        got = [cid for cid, _s, _p in store.search(query, 10, scope=SMALL)]
        assert got == _exact_in(ids, vectors, payloads, query, 10, SMALL)
        assert len(got) == 10
    # Unscoped is what it was.
    assert [c for c, _s, _p in store.search(QUERIES[0], 5)] == [
        c for c, _s, _p in store.search(QUERIES[0], 5, scope=None)
    ]
    assert store.search(QUERIES[0], 5, scope=VectorScope.from_criteria("a", ["b"])) == []


lancedb = pytest.importorskip("lancedb", reason="lancedb not installed")

from pheasant.search import vector_ann  # noqa: E402
from pheasant.search.vector_store import LanceDBVectorStore  # noqa: E402


def _lance(location, n: int = 2000, **settings) -> tuple[LanceDBVectorStore, tuple]:
    store = LanceDBVectorStore(location, VectorStoreSettings(**settings))
    rows = _rows(n)
    store.upsert(*rows)
    return store, rows


@pytest.mark.parametrize(
    "settings",
    [
        {},
        {"resident": True},
        {"resident": True, "resident_dtype": "int8", "resident_rescore": 4},
    ],
    ids=["disk", "resident-float32", "resident-int8"],
)
def test_lancedb_answers_the_exact_top_k_inside_the_scope(tmp_path: Path, settings) -> None:
    store, (ids, vectors, payloads) = _lance(tmp_path / "v", **settings)
    if store._resident is not None:
        store._resident.background = False
    for query in QUERIES:
        got = [cid for cid, _s, _p in store.search(query, 10, scope=SMALL)]
        assert got == _exact_in(ids, vectors, payloads, query, 10, SMALL)
        assert all(
            p["source_id"] == "kb~small" for _c, _s, p in store.search(query, 3, scope=SMALL)
        )
    if store._resident is not None:
        assert store._resident._snapshot is not None, "answered from disk, not memory"


def test_int8_with_rescoring_returns_the_float32_ranking(tmp_path: Path) -> None:
    exact, _rows_exact = _lance(tmp_path / "exact", resident=True)
    small, _rows_small = _lance(
        tmp_path / "int8", resident=True, resident_dtype="int8", resident_rescore=4
    )
    exact._resident.background = small._resident.background = False
    for query in QUERIES:
        want = exact.search(query, 20)
        got = small.search(query, 20)
        assert [c for c, _s, _p in got] == [c for c, _s, _p in want]
        assert np.allclose([s for _c, s, _p in got], [s for _c, s, _p in want], atol=1e-5)
    snapshot = small._resident._snapshot
    assert snapshot.matrix.dtype == np.int8
    table = small._table()
    assert small._resident._bytes_for(table) < exact._resident._bytes_for(table) / 3


def test_the_source_bitmap_index_is_built_only_past_the_row_floor(tmp_path: Path) -> None:
    default, _ = _lance(tmp_path / "a", n=300)
    default.flush()
    assert not [i for i in default._table().list_indices() if "source_id" in i.columns]
    indexed, _ = _lance(tmp_path / "b", n=300, ann_min_rows=100)
    indexed.flush()
    assert [i for i in indexed._table().list_indices() if "source_id" in i.columns]
    hits = indexed.search(QUERIES[0], 3, scope=SMALL)
    assert len(hits) == 3 and all(p["source_id"] == "kb~small" for _c, _s, p in hits)


def test_ivf_rq_is_an_index_kind(tmp_path: Path) -> None:
    assert vector_ann._build_options("ivf_rq", 10_000, 1536) == {
        "index_type": "IVF_RQ",
        "num_partitions": 100,
    }
    store, (ids, vectors, payloads) = _lance(
        tmp_path / "v", ann_index="ivf_rq", ann_min_rows=0, ann_nprobes=64
    )
    store.flush()
    assert [i for i in store._table().list_indices() if "vector" in i.columns]
    got = [cid for cid, _s, _p in store.search(QUERIES[0], 10)]
    truth = _exact_in(ids, vectors, payloads, QUERIES[0], 10, VectorScope())
    assert len(got) == 10 and len(set(truth) & set(got)) >= 6


def test_an_object_store_uri_is_a_location() -> None:
    store = LanceDBVectorStore("memory://pheasant-test", VectorStoreSettings())
    assert store.remote and store.directory is None
    store.upsert(*_rows(200))
    assert store.count() == 200
    assert len(store.search(QUERIES[0], 4, scope=SMALL)) == 2  # only two small rows
