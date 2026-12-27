from __future__ import annotations

import time
from pathlib import Path

import pytest

from pheasant.search import embedding_selection, embedding_spaces
from pheasant.search.vector_location import BASE_SPACE
from pheasant.search.vector_store import vector_searcher_from_config
from pheasant.sync.engine import SyncEngine
from pheasant.sync.fingerprint import EMBEDDING_SCOPE
from tests.test_model_catalog import _config


def _write(tmp_path: Path, name: str, text: str) -> None:
    (tmp_path / "ws" / "notes" / name).write_text(text, encoding="utf-8")


@pytest.fixture(params=["numpy", "lancedb"])
def store(request) -> str:
    if request.param == "lancedb":
        pytest.importorskip("lancedb")
    return request.param


@pytest.fixture
def indexed(tmp_path, monkeypatch, store):
    monkeypatch.setenv("TEST_FOUNDRY_KEY", "k-123")
    config = _config(tmp_path, search={"vector_store": {"provider": store}})
    for number in range(4):
        _write(tmp_path, f"n{number}.md", f"# N{number}\n\nbird{number} lives in field{number}\n")
    engine = SyncEngine(config)
    engine.state.migrate()
    engine.sync_source("notes", "full")
    yield engine
    engine.close()


def _switch(engine: SyncEngine, target: str) -> dict | None:
    kb = engine.config.knowledge_base_id
    previous = embedding_selection.active_id(engine.config, engine.state)
    begun = embedding_spaces.begin(engine.config, engine.state, previous, target)
    embedding_selection.select(engine.state, kb, target, "test")
    embedding_selection.forget(engine.config)
    return begun


def _store_settings(engine: SyncEngine) -> dict:
    return {"vector_store": engine.config.search.vector_store.model_dump()}


def _living(engine: SyncEngine) -> set[str]:
    return {str(row["id"]) for row in engine.state.rows("SELECT id FROM chunks")}


def _state(engine: SyncEngine) -> dict:
    return embedding_spaces.describe(engine.config, engine.state)


def test_the_old_index_answers_until_the_new_one_is_whole(indexed, tmp_path, monkeypatch):
    kb = indexed.config.knowledge_base_id
    before = indexed.vectors.store.chunk_ids()
    recorded = indexed.state.get_fingerprint(EMBEDDING_SCOPE) or embedding_selection.default_space(
        indexed.config
    )
    begun = _switch(indexed, "large")
    assert begun["state"] == "building"
    seen: list[tuple] = []
    whole = embedding_spaces._embed

    def watched(state, indexer, ids, done):
        replica = _config(
            tmp_path, search={"vector_store": indexed.config.search.vector_store.model_dump()}
        )
        embedding_selection.apply_active(replica, state)
        searcher = vector_searcher_from_config(replica, state)
        hits = searcher.search("bird2 field2")
        seen.append((replica.search.embeddings.dimensions, searcher.store.space, len(hits)))
        return whole(state, indexer, ids, done)

    monkeypatch.setattr(embedding_spaces, "_embed", watched)
    report = embedding_selection.ensure_space(indexed)
    assert report["state"] == "serving" and report["dropped"] is False
    assert seen and all(dims == 32 and space == BASE_SPACE and hits for dims, space, hits in seen)
    assert indexed.config.search.embeddings.dimensions == 96
    assert indexed.vectors.store.space == begun["space"]
    assert indexed.vectors.store.dimensions() == 96
    assert indexed.vectors.store.chunk_ids() == _living(indexed) == before
    assert indexed.state.get_fingerprint(EMBEDDING_SCOPE) != recorded
    state = _state(indexed)
    assert state["serving"] == "large" and state["previous"]["embedding"] == "small"
    assert state["checks"]["ok"] and state["checks"]["found_itself"] == state["checks"]["sampled"]
    assert embedding_spaces.pointer(indexed.state, kb)["generation"] == 2


def test_an_edit_and_a_removal_while_it_builds_are_in_the_new_index(indexed, tmp_path, monkeypatch):
    _switch(indexed, "large")
    whole = embedding_spaces._embed
    acted: list[bool] = []

    def edited(state, indexer, ids, done):
        result = whole(state, indexer, ids, done)
        if not acted:
            acted.append(True)
            _write(tmp_path, "n1.md", "# Note 1\n\nrewritten while the index was built\n")
            (tmp_path / "ws" / "notes" / "n3.md").unlink()
            indexed.sync_source("notes", "incremental")
        return result

    monkeypatch.setattr(embedding_spaces, "_embed", edited)
    assert embedding_selection.ensure_space(indexed)["state"] == "serving"
    assert acted
    assert indexed.vectors.store.chunk_ids() == _living(indexed)


def test_switching_back_reuses_the_old_index_and_embeds_only_what_changed(indexed, tmp_path):
    _switch(indexed, "large")
    embedding_selection.ensure_space(indexed)
    _write(tmp_path, "n0.md", "# Note 0\n\nwritten after the switch\n")
    indexed.sync_source("notes", "incremental")
    changed = _living(indexed)

    back = _switch(indexed, "small")
    assert back == {"space": BASE_SPACE, "state": "building", "reused": True}
    report = embedding_selection.ensure_space(indexed)
    assert report["state"] == "serving" and 0 < report["embedded"] < len(changed)
    assert indexed.vectors.store.space == BASE_SPACE
    assert indexed.vectors.store.dimensions() == 32
    assert indexed.vectors.store.chunk_ids() == changed
    found = indexed.vector_searcher().search("written after the switch")
    assert found and found[0]["relative_path"] == "n0.md"


def test_an_index_that_fails_its_check_is_never_put_in_service(indexed, monkeypatch):
    _switch(indexed, "large")
    monkeypatch.setattr(
        embedding_spaces,
        "level",
        lambda state, indexer, source=None, done=None: (0, 0),
    )
    report = embedding_selection.ensure_space(indexed)
    assert report["state"] == "failed"
    assert indexed.config.search.embeddings.dimensions == 32
    assert indexed.vectors.store.space == BASE_SPACE
    state = _state(indexed)
    assert state["serving"] == "small" and "missing" in state["building"]["note"]
    assert indexed.vector_searcher().search("bird2 field2")


def test_a_cutover_is_fenced_and_a_cancelled_build_stays_out(indexed, monkeypatch):
    kb = indexed.config.knowledge_base_id
    _switch(indexed, "large")
    held, row, entry = embedding_spaces.pending(indexed)
    indexer = embedding_spaces._indexer(indexed, entry, row["space_id"])
    indexed.state.execute(
        "UPDATE embedding_pointer SET generation=generation+1 WHERE kb_id=?", (kb,)
    )
    with pytest.raises(embedding_spaces.CutoverRefused):
        embedding_spaces._cut_over(indexed, held, row, indexer)
    assert _state(indexed)["serving"] == "small"
    _switch(indexed, "small")
    held = embedding_spaces.pointer(indexed.state, kb)
    with pytest.raises(embedding_spaces.CutoverRefused):
        embedding_spaces._cut_over(indexed, held, row, indexer)
    indexer.close()
    assert embedding_selection.ensure_space(indexed) is None
    assert _state(indexed)["serving"] == "small"


def test_an_interrupted_build_resumes_and_a_restart_serves_the_old_index(
    indexed, tmp_path, monkeypatch
):
    _switch(indexed, "large")
    whole = embedding_spaces.check
    monkeypatch.setattr(
        embedding_spaces, "check", lambda *_a, **_k: (_ for _ in ()).throw(OSError("killed"))
    )
    with pytest.raises(OSError):
        embedding_selection.ensure_space(indexed)
    monkeypatch.setattr(embedding_spaces, "check", whole)
    settings = {"vector_store": indexed.config.search.vector_store.model_dump()}
    restarted = SyncEngine(_config(tmp_path, search=settings))
    try:
        assert restarted.config.search.embeddings.dimensions == 32
        report = embedding_selection.ensure_space(restarted)
        assert report["state"] == "serving" and report["embedded"] == 0
        assert restarted.vectors.store.dimensions() == 96
    finally:
        restarted.close()


def test_a_sync_that_began_before_the_switch_is_carried_over(indexed, tmp_path):
    embedding_selection.ensure_space(indexed)
    settings = {"vector_store": indexed.config.search.vector_store.model_dump()}
    other = SyncEngine(_config(tmp_path, search=settings))
    try:
        with embedding_spaces.prepared(indexed, "notes"):
            _switch(other, "large")
            assert embedding_selection.ensure_space(other)["state"] == "serving"
            _write(tmp_path, "late.md", "# Late\n\nwritten by the older run\n")
            indexed._sync_source("notes", "incremental")
            assert indexed.vectors.store.space == BASE_SPACE
        assert indexed.vectors.store.space != BASE_SPACE
        assert indexed.vectors.store.chunk_ids() == _living(indexed)
    finally:
        other.close()


def test_the_replaced_index_is_kept_for_its_window_and_then_removed(indexed, monkeypatch):
    kb = indexed.config.knowledge_base_id
    _switch(indexed, "large")
    embedding_selection.ensure_space(indexed)
    _switch(indexed, "small")
    embedding_selection.ensure_space(indexed)
    folder = Path(indexed.vectors.store.directory) / "spaces"
    assert len(list(folder.iterdir())) == 1
    embedding_selection.ensure_space(indexed)
    assert _state(indexed)["previous"]["embedding"] == "large"
    indexed.state.execute(
        "UPDATE embedding_spaces SET retire_after=? WHERE kb_id=? AND state='previous'",
        ("2020-01-01T00:00:00+00:00", kb),
    )
    embedding_selection.ensure_space(indexed)
    assert _state(indexed)["previous"] is None
    assert list(folder.iterdir()) == []
    assert indexed.vectors.store.chunk_ids() == _living(indexed)
    again = _switch(indexed, "large")
    assert again["reused"] is False


def test_the_sweep_after_a_switch_finds_what_a_writer_left_behind(indexed, monkeypatch):
    _switch(indexed, "large")
    embedding_selection.ensure_space(indexed)
    lost = sorted(_living(indexed))[0]
    indexed.vectors.store.delete(chunk_ids=[lost])
    monkeypatch.setattr(embedding_spaces, "SWEEP_AFTER_SECONDS", -1.0)
    embedding_selection.ensure_space(indexed)
    assert indexed.vectors.store.chunk_ids() == _living(indexed)
    kb = indexed.config.knowledge_base_id
    assert embedding_spaces.pointer(indexed.state, kb)["swept_at"]


def test_a_search_in_flight_never_mixes_two_indexes(indexed):
    searcher = indexed.vector_searcher()
    embedder, store = searcher.embedder, searcher.store
    _switch(indexed, "large")
    embedding_selection.ensure_space(indexed)
    fresh = indexed.vector_searcher()

    class Swapping:
        dim, model = embedder.dim, embedder.model

        def embed(self, texts):
            vectors = embedder.embed(texts)
            searcher.__dict__.update(fresh.__dict__)
            return vectors

    searcher.embedder = Swapping()
    assert searcher.search("bird2 field2")
    assert searcher.store is not store
    assert searcher.search("bird2 field2")


def test_side_by_side_can_be_turned_off(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_FOUNDRY_KEY", "k-123")
    config = _config(
        tmp_path, search={"vector_store": {"provider": "numpy", "side_by_side": False}}
    )
    engine = SyncEngine(config)
    engine.state.migrate()
    engine.sync_source("notes", "full")
    assert _switch(engine, "large") is None
    started = time.monotonic()
    assert embedding_selection.ensure_space(engine)["dropped"] is True
    assert time.monotonic() - started < 30
    assert engine.vectors.store.dimensions() == 96
    engine.close()
