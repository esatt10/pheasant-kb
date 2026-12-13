"""Embedding reuse: a chunk whose exact text is already embedded costs no model call.

Chunk ids carry source and path, so the same text under a second source (a
copied folder, a pooled knowledge base holding the same repository) used to be
embedded again. `search.embedding_reuse` copies the stored vector instead,
which is exact because the embedder only ever sees the chunk's text.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from tests.conftest import make_vector_engine, run_sync


def _with_copy(tmp_path: Path, *, reuse: bool = True, provider: str = "numpy") -> Any:
    engine = make_vector_engine(tmp_path, vector_provider=provider)
    notes = Path(engine.config.sources[0].path)
    copy = notes.parent / "copy"
    shutil.copytree(notes, copy)
    from pheasant.config.schema import PheasantConfig
    from pheasant.sync.engine import SyncEngine

    data = engine.config.model_dump(mode="json")
    data["sources"].append({"name": "copy", "type": "markdown_folder", "path": str(copy)})
    data["search"]["embeddings"]["reuse_vectors"] = reuse
    return SyncEngine(PheasantConfig.model_validate(data))


def _count_embedded(engine: Any) -> list[str]:
    seen: list[str] = []
    embedder = engine.vectors.embedder
    original = embedder.embed

    def counting(texts: list[str]) -> list[list[float]]:
        seen.extend(texts)
        return original(texts)

    embedder.embed = counting
    return seen


def test_the_same_text_under_another_source_is_not_embedded_again(tmp_path: Path) -> None:
    engine = _with_copy(tmp_path)
    embedded = _count_embedded(engine)
    first = run_sync(engine, source_name="notes", mode="full")
    assert first.details["embedded_chunks"] > 0
    assert first.details["reused_vectors"] == 0
    calls_after_first = len(embedded)

    second = run_sync(engine, source_name="copy", mode="full")
    assert len(embedded) == calls_after_first, "the copy's text reached the embedder"
    assert second.details["embedded_chunks"] == 0
    assert second.details["reused_vectors"] == first.details["embedded_chunks"]

    store = engine.vectors.store
    rows = engine.state.rows("SELECT id, source_id, text_hash FROM chunks ORDER BY id")
    by_hash: dict[str, dict[str, str]] = {}
    for row in rows:
        by_hash.setdefault(str(row["text_hash"]), {})[str(row["source_id"])] = str(row["id"])
    pairs = [ids for ids in by_hash.values() if {"notes", "copy"} <= set(ids)]
    assert pairs
    for ids in pairs:
        vectors = store.vectors_for([ids["notes"], ids["copy"]])
        assert vectors[ids["notes"]] == vectors[ids["copy"]]
    # The reused vector carries the copy's own payload, so scoping and pruning
    # treat it as the copy's.
    copy_hits = engine.vector_searcher().search(
        "automobile inspection", source_name="copy", max_results=5
    )
    assert copy_hits and all(hit["provenance"]["source_id"] == "copy" for hit in copy_hits)


def test_reuse_is_exact_on_lancedb(tmp_path: Path) -> None:
    import pytest

    pytest.importorskip("lancedb")
    engine = _with_copy(tmp_path, provider="lancedb")
    embedded = _count_embedded(engine)
    run_sync(engine, source_name="notes", mode="full")
    before = len(embedded)
    second = run_sync(engine, source_name="copy", mode="full")
    assert len(embedded) == before
    assert second.details["reused_vectors"] > 0


def test_reuse_can_be_turned_off(tmp_path: Path) -> None:
    engine = _with_copy(tmp_path, reuse=False)
    embedded = _count_embedded(engine)
    run_sync(engine, source_name="notes", mode="full")
    before = len(embedded)
    second = run_sync(engine, source_name="copy", mode="full")
    assert len(embedded) > before
    assert second.details["reused_vectors"] == 0


def test_a_failing_lookup_embeds_as_before(tmp_path: Path) -> None:
    engine = _with_copy(tmp_path)

    def broken(_hashes: list[str]) -> dict[str, list[str]]:
        raise RuntimeError("database went away")

    engine.vectors.donors = broken
    embedded = _count_embedded(engine)
    run_sync(engine, source_name="notes", mode="full")
    before = len(embedded)
    second = run_sync(engine, source_name="copy", mode="full")
    assert len(embedded) > before
    assert second.details["reused_vectors"] == 0
