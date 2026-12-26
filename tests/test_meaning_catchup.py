from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pheasant.persistence import reconcile_outbox
from pheasant.sync import file_order, meaning
from pheasant.telemetry.spend import SpendLimitReached
from tests.conftest import make_vector_engine, run_sync


def _engine(tmp_path: Path) -> Any:
    engine = make_vector_engine(tmp_path)
    engine.embeds_later = True
    return engine


def _embedded(engine: Any) -> list[str]:
    seen: list[str] = []
    original = engine.vectors.embedder.embed

    def counting(texts: list[str]) -> list[list[float]]:
        seen.extend(texts)
        return original(texts)

    engine.vectors.embedder.embed = counting
    return seen


def _owed(engine: Any) -> list[dict[str, Any]]:
    return reconcile_outbox.meaning_owed(engine.state, engine.config.knowledge_base_id)


def _ids(engine: Any) -> set[str]:
    return {str(row["id"]) for row in engine.state.rows("SELECT id FROM chunks")}


def _drain(catcher: meaning.Catcher, rounds: int = 50) -> None:
    for _ in range(rounds):
        if not catcher.round():
            return


def test_words_are_searchable_before_any_embedding_is_asked_for(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    seen = _embedded(engine)
    result = run_sync(engine, source_name="notes", mode="full")
    assert seen == []
    chunks = _ids(engine)
    assert chunks and result.details["owed_chunks"] == len(chunks)
    assert engine.state.get_source("notes")["last_indexed_at"]
    assert [row["left"] for row in _owed(engine)] == [len(chunks)]
    lag = reconcile_outbox.lag(engine.state, engine.config.knowledge_base_id)
    assert "notes" not in lag["sources"], "owed embeddings are not owed links"

    _drain(meaning.Catcher(engine))
    assert engine.vectors.stored(sorted(chunks)) == chunks
    assert _owed(engine) == [] and len(seen) == len(chunks)


def test_a_restart_resumes_and_pays_for_nothing_twice(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    seen = _embedded(engine)
    run_sync(engine, source_name="notes", mode="full")
    engine.vectors.queue_size = 1
    first = meaning.Catcher(engine)
    first.round()
    assert len(seen) == 1
    _drain(meaning.Catcher(engine))
    assert len(seen) == len(_ids(engine)) and _owed(engine) == []


def test_a_spent_allowance_pauses_meaning_only(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    run_sync(engine, source_name="notes", mode="full")
    original = engine.vectors.embedder.embed

    def refuse(texts: list[str]) -> list[list[float]]:
        raise SpendLimitReached(500.0, 500.0)

    engine.vectors.embedder.embed = refuse
    catcher = meaning.Catcher(engine)
    assert catcher.round() is False
    assert [row["blocked"] for row in _owed(engine)] == [meaning.SPEND]
    assert run_sync(engine, source_name="notes", mode="incremental").status == "healthy"

    engine.vectors.embedder.embed = original
    catcher._until = 0.0
    _drain(catcher)
    assert _owed(engine) == []


def test_removing_a_source_cancels_what_it_owes(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    run_sync(engine, source_name="notes", mode="full")
    assert _owed(engine)
    engine.state.delete_source("notes")
    assert _owed(engine) == []


def test_a_passage_removed_while_it_is_embedded_is_not_stored(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    run_sync(engine, source_name="notes", mode="full")
    rows = engine.state.rows("SELECT id, artifact_id, source_id, text, text_hash FROM chunks")
    items = [dict(row) for row in rows]
    gone = str(items[0]["id"])
    engine.vectors.embed_owed(items, lambda ids: {one for one in ids if one != gone})
    assert engine.vectors.stored([str(item["id"]) for item in items]) == _ids(engine) - {gone}


def test_work_added_during_a_round_is_not_closed_with_it(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    run_sync(engine, source_name="notes", mode="full")
    kb = engine.config.knowledge_base_id
    before = _owed(engine)[0]["rev"]
    meaning.owe(engine, "notes", 1)
    assert not reconcile_outbox.finish_meaning(engine.state, kb, "notes", before, None)
    assert _owed(engine)


def test_fifty_workspaces_take_turns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _engine(tmp_path)
    catcher = meaning.Catcher(engine)
    monkeypatch.setattr(catcher, "_workspace", lambda source: source.split("-")[0])
    rows = [{"source_id": f"w{n}-s0"} for n in range(50)]
    rows += [{"source_id": f"w0-s{n}"} for n in range(1, 40)]
    turn = [row["source_id"].split("-")[0] for row in catcher._fair(rows)]
    assert len(turn) == 50 and len(set(turn)) == 50


def test_useful_files_come_first() -> None:
    paths = ["tests/test_a.py", "src/a.py", "docs/guide.md", "README.md", "vendor/x/README.md"]
    assert sorted(paths, key=file_order.rank) == [
        "README.md",
        "docs/guide.md",
        "src/a.py",
        "tests/test_a.py",
        "vendor/x/README.md",
    ]
