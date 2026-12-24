from __future__ import annotations

import json
import threading
import time
from concurrent.futures import Future
from pathlib import Path

import pytest

from pheasant.graph.simple import SimpleMultiDiGraph
from pheasant.sync import engine as engine_module
from pheasant.sync import graph_flush, page_batches
from pheasant.sync.cancellation import SyncRun, request_cancel
from pheasant.sync.engine import SyncEngine
from tests.test_row_writer import _config, _content

PAGES = 24
CLOCKS = {"last_indexed_at", "version_from", "path", "mtime", "valid_from", "valid_to", "metadata"}


def _write(workspace: Path, marker: str = "", only: range | None = None) -> None:
    for index in only or range(PAGES):
        folder = workspace / f"part{index % 3}" / f"deep{index % 5}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"page{index}.md").write_text(
            f"# Page {index}\n\nGateway Service {index % 4} talks to Billing Engine.{marker}\n\n"
            f"See [next](page{(index + 15) % PAGES}.md) and https://example.com/{index % 3}.\n\n"
            f"## Setup {index}\n\nInstall Payment Router {marker}.\n"
        )
    (workspace / "tool.py").write_text(f"import json\n\n\ndef run():\n    return '{marker}'\n")


def _rows(engine: SyncEngine) -> dict[str, list[str]]:
    found = {}
    for table in ("artifacts", "chunks", "chunks_fts", "symbols", "artifact_terms"):
        found[table] = sorted(
            json.dumps({k: v for k, v in dict(row).items() if k not in CLOCKS}, default=str)
            for row in engine.state.rows(f"SELECT * FROM {table}")
        )
    found["versions"] = sorted(
        f"{row['artifact_id']} {row['sha256']} {row['reason']}"
        for row in engine.state.rows("SELECT artifact_id, sha256, reason FROM document_versions")
    )
    return found


def _workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write(workspace)
    return workspace


@pytest.fixture
def open_engine():
    opened = []

    def build(config, **changes):
        engine = SyncEngine(config, defer_persisted_graph_load=True)
        opened.append(engine)
        return engine

    yield build
    for engine in opened:
        engine.close()


@pytest.mark.parametrize("mode", ["incremental", "full"])
def test_pages_saved_together_equal_pages_saved_one_at_a_time(
    tmp_path, monkeypatch, database_variable, open_engine, mode
):
    workspace = _workspace(tmp_path)
    results = []
    for size in (1, 32):
        monkeypatch.setattr(engine_module, "PAGES", size)
        _write(workspace)
        engine = open_engine(_config(tmp_path / f"s{size}", workspace, database_variable()))
        first = engine.sync_source("docs", mode)
        assert first.indexed_artifacts == PAGES + 1
        loaded = (_rows(engine), _content(engine))
        time.sleep(1.1)
        _write(workspace, " changed", range(0, PAGES, 2))
        (workspace / "part1" / "deep1" / "page1.md").unlink()
        edited = engine.sync_source("docs", mode)
        assert edited.status == "healthy"
        results.append((loaded, _rows(engine), _content(engine)))
    assert results[0] == results[1]
    assert results[0][1]["versions"]


def test_a_first_load_needs_far_fewer_statements_than_pages(tmp_path, monkeypatch, open_engine):
    from pheasant.persistence import pg_driver

    counted = []
    execute = pg_driver.Connection.execute
    monkeypatch.setattr(
        pg_driver.Connection,
        "execute",
        lambda self, sql, *a, **k: counted.append(sql) or execute(self, sql, *a, **k),
    )
    engine = open_engine(_config(tmp_path / "s", _workspace(tmp_path)))
    counted.clear()
    engine.sync_source("docs", "incremental")
    writes = [sql for sql in counted if "chunks" in sql or "artifact" in sql or "graph_" in sql]
    assert len(writes) < PAGES * 4, len(writes)


def test_a_stop_drops_the_pages_still_held_and_the_next_sync_reads_them(
    tmp_path, monkeypatch, database_variable, open_engine
):
    monkeypatch.setattr(page_batches, "HELD_SECONDS", 60)
    monkeypatch.setattr(engine_module, "PAGES", 10)
    workspace = _workspace(tmp_path)
    engine = open_engine(_config(tmp_path / "s", workspace, database_variable()))
    seen = []

    def progress(phase, *_args, **_kwargs):
        if phase == "indexing":
            seen.append(phase)
            if len(seen) == 14:
                assert request_cancel(engine.state, "docs", requested_by="test")

    poll = SyncRun.poll
    monkeypatch.setattr(SyncRun, "poll", lambda self, force=False: poll(self, force=True))
    result = engine.sync_source("docs", "incremental", on_progress=progress)
    assert result.status == "cancelled"
    assert result.indexed_artifacts in (10, 20)
    assert result.details["cancelled"]["processed_items"] == result.indexed_artifacts
    held = engine.state.rows("SELECT count(*) AS n FROM artifacts")[0]["n"]
    assert held == result.indexed_artifacts
    finished = engine.sync_source("docs", "incremental")
    assert finished.indexed_artifacts == PAGES + 1 - result.indexed_artifacts
    clean = open_engine(_config(tmp_path / "clean", workspace, database_variable()))
    clean.sync_source("docs", "incremental")
    assert (_rows(engine), _content(engine)) == (_rows(clean), _content(clean))


@pytest.mark.parametrize("where", ["graph", "enrichment"])
def test_a_crash_inside_a_batch_is_finished_by_the_next_sync(
    tmp_path, monkeypatch, database_variable, open_engine, where
):
    monkeypatch.setattr(graph_flush, "BATCH", 5)
    monkeypatch.setattr(graph_flush, "HOLD_SECONDS", 0)
    workspace = _workspace(tmp_path)
    config = _config(tmp_path / "s", workspace, database_variable())
    engine = open_engine(config)
    if where == "enrichment":
        monkeypatch.setattr(
            engine.state, "replace_enrichments", lambda *_: (_ for _ in ()).throw(OSError("gone"))
        )
    else:
        save, calls = engine.graph_store.save, []

        def failing(*args, **kwargs):
            calls.append(1)
            if len(calls) > 12:
                raise OSError("gone")
            return save(*args, **kwargs)

        monkeypatch.setattr(engine.graph_store, "save", failing)
    with pytest.raises(OSError, match="gone"):
        engine.sync_source("docs", "incremental")
    _write(workspace, " later", range(0, PAGES, 3))
    after = open_engine(config)
    assert after.sync_source("docs", "incremental").status == "healthy"
    clean = open_engine(_config(tmp_path / "clean", workspace, database_variable()))
    clean.sync_source("docs", "incremental")
    assert _content(after) == _content(clean)
    ours, theirs = _rows(after), _rows(clean)
    ours.pop("versions"), theirs.pop("versions")
    assert ours == theirs


def test_a_document_is_written_before_anything_it_owns():
    graph = SimpleMultiDiGraph()
    graph.add_node("chunk:a", type="chunk", artifact_id="file:a")
    graph.add_node("heading:a", type="heading", artifact_id="file:a")
    graph.add_node("file:a", type="markdown_document")
    assert graph.pending_keys()[0] == "file:a"


def test_held_pages_are_saved_when_the_next_one_is_slow():
    future: Future = Future()
    saved = []

    def idle():
        saved.append(True)
        threading.Timer(0.01, future.set_result, ["page"]).start()

    assert page_batches.settled(future, idle) == "page"
    assert saved == [True]
    ready: Future = Future()
    ready.set_result("now")
    assert page_batches.settled(ready, lambda: saved.append(True)) == "now"
    assert saved == [True]
