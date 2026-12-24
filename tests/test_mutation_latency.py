from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from pheasant.persistence import artifact_outbox
from pheasant.services import ServiceContext, artifacts, visibility
from pheasant.services.archive import Indexing
from pheasant.sync.engine import SyncEngine
from pheasant.sync.queue import IndexTask


def test_source_mutation_predicates_use_indexes(loaded_config):
    from pheasant.persistence.derived_indexes import migrate_derived_indexes

    engine = SyncEngine(loaded_config, defer_persisted_graph_load=True)
    try:
        migrate_derived_indexes(engine.state)
        for table in ("chunks", "symbols", "artifact_terms", "memory_records"):
            if engine.state.dialect.is_postgres:
                indexes = engine.state.rows(
                    "SELECT indexname FROM pg_indexes WHERE tablename=?", (table,)
                )
                assert f"idx_{table}_source_id" in {r["indexname"] for r in indexes}
            else:
                plan = engine.state.rows(
                    f"EXPLAIN QUERY PLAN SELECT * FROM {table} WHERE source_id=?", ("probe",)
                )
                assert any(f"idx_{table}_source_id" in r["detail"] for r in plan), plan
    finally:
        engine.close()


def test_source_removal_never_loads_the_corpus(loaded_config, monkeypatch):
    first = SyncEngine(loaded_config)
    first.sync_source("architecture-notes", "full")
    kb = loaded_config.knowledge_base_id
    before = first.graph_store.rows.get_nodes(kb, [kb])[kb]
    first.close()
    engine = SyncEngine(loaded_config, defer_persisted_graph_load=True)
    monkeypatch.setattr(engine.graph_store, "load", lambda *_: pytest.fail("whole graph loaded"))
    try:
        engine.remove_source("architecture-notes")
        engine.remove_source("architecture-notes")
        assert not engine.state.rows(
            "SELECT id FROM artifacts WHERE source_id=?", ("architecture-notes",)
        )
        assert engine.graph_store.rows.get_nodes(kb, [kb])[kb] == before
        assert engine.state.source_removed("architecture-notes")
        assert not engine.state.rows(
            "SELECT node_id FROM graph_nodes WHERE source_id=?", ("architecture-notes",)
        )
    finally:
        engine.close()


def test_cold_source_removal_reads_only_memory_provenance(loaded_config, tmp_path, monkeypatch):
    from pheasant.artifacts.source_removal import retire_source_memories
    from pheasant.artifacts.store import MemoryStore
    from pheasant.config.schema import PheasantConfig

    data = loaded_config.model_dump(mode="json")
    memory_path = tmp_path / "memory"
    data["sources"].append({"name": "memory", "type": "memory", "path": str(memory_path)})
    config = PheasantConfig.model_validate(data)
    record, _ = MemoryStore(memory_path).append("Supported by the notes.", scope="org")
    engine = SyncEngine(config)
    try:
        engine.sync_source("architecture-notes", "full")
        engine.sync_source("memory", "full")
        memory_id = engine.state.rows(
            "SELECT artifact_id FROM memory_records WHERE record_id=?", (record.record_id,)
        )[0]["artifact_id"]
        target = engine.state.rows(
            "SELECT id FROM artifacts WHERE source_id=? LIMIT 1", ("architecture-notes",)
        )[0]["id"]
        engine.graph_builder.upsert_edge(memory_id, target, "about", {"source_id": "memory"})
        engine.graph_store.save(config.knowledge_base_id, engine.graph_builder.graph)
        engine._graph_loaded = False
        monkeypatch.setattr(
            engine.graph_store, "load", lambda *_: pytest.fail("whole graph loaded")
        )
        retired = retire_source_memories(engine, "architecture-notes")
        assert retired["archived"] == 1
        assert not MemoryStore(memory_path).list_records()
    finally:
        engine.close()


def _fleet(engine: SyncEngine, monkeypatch) -> ServiceContext:
    monkeypatch.setattr(artifacts, "_wake_projection", lambda _: None)
    return ServiceContext(
        config=engine.config,
        state=engine.state,
        searcher=None,
        engine=engine,
        indexing=Indexing(local=False, start_sync=lambda _: {}),
    )


def _project(engine: SyncEngine):
    return engine.apply_index_task(
        IndexTask(
            id="projection",
            source_id="artifacts",
            mode="incremental",
            payload={"operation": "project_artifacts"},
        )
    )


def test_report_is_searchable_before_later_work_finishes(loaded_config, monkeypatch):
    from pheasant.search.hybrid import HybridSearch
    from pheasant.search.text_store import SearchStore
    from pheasant.sync import artifact_projection

    loaded_config.artifacts.index_on_save = True
    engine = SyncEngine(loaded_config, defer_persisted_graph_load=True)
    context = _fleet(engine, monkeypatch)
    try:
        artifacts.save(context, artifacts.SaveRequest(title="Seed", markdown="seed content"))
        _project(engine)
        saved = [
            artifacts.save(context, artifacts.SaveRequest(title=title, markdown="quartzsignal"))
            for title in ("First report", "Second report")
        ]
        observed = []
        before = visibility.status(context, saved[0]["visibility"])["watermark"]
        publish = artifact_projection.publish_item

        def interrupt_after_first(*args):
            publish(*args)
            states = [visibility.status(context, item["visibility"]) for item in saved]
            if sum(s["visible"] for s in states) != 1:
                return
            assert all(s["watermark"] == before for s in states)
            search = HybridSearch(SearchStore(engine.state))
            result = search.search_context(
                engine.config.knowledge_base_id,
                "quartzsignal",
                graph=engine.graph_builder.graph,
                mode="text",
            )
            assert result["results"]
            observed.append(states)
            raise RuntimeError("later work blocked")

        monkeypatch.setattr(artifact_projection, "publish_item", interrupt_after_first)
        with pytest.raises(RuntimeError, match="later work blocked"):
            _project(engine)
        assert observed
    finally:
        engine.close()


def test_projection_notification_wakes_queue_without_resync(loaded_config, monkeypatch):
    from types import SimpleNamespace

    from pheasant.services.artifact_dispatch import _notify_projection
    from pheasant.sync import queue

    published = []
    closed = []
    broker = SimpleNamespace(publish=published.append, close=lambda: closed.append(True))
    monkeypatch.setattr(queue, "queue_from_config", lambda *_: broker)
    context = SimpleNamespace(config=loaded_config, state=None)
    _notify_projection(context)
    _notify_projection(context)
    assert len(closed) == 2
    assert published[0].id != published[1].id
    assert published[0].publish_id != published[1].publish_id
    assert all(t.payload == {"operation": "project_artifacts"} for t in published)
    assert all(t.source_id == "artifacts" for t in published)

    def failed(_):
        raise RuntimeError("broker unavailable")

    broker.publish = failed
    with pytest.raises(RuntimeError, match="broker unavailable"):
        _notify_projection(context)
    assert len(closed) == 3


def test_save_is_durable_before_landing_and_pending_delete_cannot_resurrect(
    loaded_config, monkeypatch
):
    loaded_config.artifacts.index_on_save = True
    engine = SyncEngine(loaded_config, defer_persisted_graph_load=True)
    context = _fleet(engine, monkeypatch)
    try:
        saved = artifacts.save(
            context, artifacts.SaveRequest(title="Pending", markdown="quartzsignal")
        )
        assert artifacts.get(context, saved["id"])["title"] == "Pending"
        assert artifact_outbox.pending(engine.state, loaded_config.knowledge_base_id)
        assert not (engine.paths.state / "uploads" / "artifacts").exists()
        removed = artifacts.delete(context, saved["id"])
        assert visibility.status(context, removed["visibility"])["state"] == "received"
        assert visibility.status(context, saved["visibility"])["state"] == "superseded"
        assert (
            artifact_outbox.pending(engine.state, loaded_config.knowledge_base_id)[0]["operation"]
            == "remove"
        )
        monkeypatch.setattr(
            engine.graph_store, "load", lambda *_: pytest.fail("whole graph loaded")
        )
        _project(engine)
        assert not artifact_outbox.pending(engine.state, loaded_config.knowledge_base_id)
        assert not engine.state.rows("SELECT id FROM artifacts WHERE source_id='artifacts'")
        assert not list((engine.paths.state / "uploads" / "artifacts").rglob("README.md"))
        final = visibility.wait_for_visible(
            context, removed["visibility"]["token"], timeout_seconds=0
        )
        assert final["state"] == "removed" and not final["visible"] and not final["timed_out"]
    finally:
        engine.close()


@pytest.mark.parametrize("failed_first", [True, False])
def test_projection_receipts_are_independent_across_sources(
    loaded_config, monkeypatch, failed_first
):
    from pheasant.sync import artifact_projection
    from pheasant.sync.engine import SyncResult

    loaded_config.artifacts.index_on_save = True
    engine = SyncEngine(loaded_config, defer_persisted_graph_load=True)
    context = _fleet(engine, monkeypatch)
    project = artifact_projection.apply
    sync = engine.sync_source
    other = "other~artifacts"
    try:
        saved = artifacts.save(
            context, artifacts.SaveRequest(title="First", markdown="quartzsignal")
        )
        token = saved["visibility"]

        def paired(writer):
            count, sources, tasks, records = project(writer)
            sources.insert(0 if failed_first else len(sources), other)
            return count + 1, sources, [*tasks, {"_sync_source": other}], records

        def interrupted(name, *args, **kwargs):
            if name != other:
                return sync(name, *args, **kwargs)
            if failed_first:
                assert not visibility.status(context, token)["visible"]
                return SyncResult(other, 0, 0, 0, 0, "failed")
            assert visibility.status(context, token)["visible"]
            raise RuntimeError("unrelated outage")

        monkeypatch.setattr(artifact_projection, "apply", paired)
        monkeypatch.setattr(engine, "sync_source", interrupted)
        if failed_first:
            assert _project(engine).status == "failed"
        else:
            with pytest.raises(RuntimeError, match="unrelated outage"):
                _project(engine)
        assert visibility.status(context, token)["visible"]
        assert not artifact_outbox.pending(engine.state, loaded_config.knowledge_base_id)
    finally:
        engine.close()


def test_projection_failure_keeps_intent_and_retry_indexes_once(loaded_config, monkeypatch):
    from pheasant.ingestion.landing_service import LocalLandingZone

    loaded_config.artifacts.index_on_save = True
    engine = SyncEngine(loaded_config, defer_persisted_graph_load=True)
    context = _fleet(engine, monkeypatch)
    original = LocalLandingZone.write
    try:
        saved = artifacts.save(
            context, artifacts.SaveRequest(title="Retry", markdown="quartzsignal")
        )
        with monkeypatch.context() as patch:
            patch.setattr(
                LocalLandingZone,
                "write",
                lambda *a, **kw: (_ for _ in ()).throw(OSError("disk offline")),
            )
            with pytest.raises(OSError, match="disk offline"):
                _project(engine)
        assert artifact_outbox.pending(engine.state, loaded_config.knowledge_base_id)[0][
            "last_error"
        ]
        assert LocalLandingZone.write is original
        token = saved["visibility"]
        assert visibility.status(context, token)["state"] == "failed"
        from pheasant.persistence import commit_fence

        commit_fence.advance(
            engine.state,
            loaded_config.knowledge_base_id,
            "artifacts",
            seq=commit_fence.issue(engine.state),
            stream_seq=0,
            lance_version=None,
        )
        assert not visibility.status(context, token)["visible"]
        result = _project(engine)
        assert artifacts.get(context, saved["id"])["index_status"] == "indexed", result
        assert visibility.status(context, token["token"])["state"] == "searchable"
        count = len(engine.state.rows("SELECT id FROM artifacts WHERE source_id='artifacts'"))
        _project(engine)
        assert count == 1
        artifacts.delete(context, saved["id"])
        monkeypatch.setattr(
            engine.graph_store, "load", lambda *_: pytest.fail("whole graph loaded")
        )
        _project(engine)
        assert not engine.state.rows("SELECT id FROM artifacts WHERE source_id='artifacts'")
    finally:
        engine.close()


def test_tombstones_exclude_all_retrieval_arms_before_cleanup(loaded_config, monkeypatch):
    from pheasant.search.hybrid import HybridSearch
    from pheasant.search.text_store import SearchStore

    engine = SyncEngine(loaded_config)
    context = ServiceContext(config=engine.config, state=engine.state, searcher=None, engine=engine)
    try:
        saved = artifacts.save(
            context, artifacts.SaveRequest(title="Hidden", markdown="quartzsignal")
        )
        engine.sync_source("artifacts", "incremental")
        fleet = _fleet(engine, monkeypatch)
        artifacts.delete(fleet, saved["id"])
        assert engine.state.rows("SELECT id FROM artifacts WHERE source_id='artifacts'")
        search = HybridSearch(SearchStore(engine.state))
        for mode in ("text", "hybrid", "graph"):
            result = search.search_context(
                engine.config.knowledge_base_id,
                "quartzsignal",
                graph=engine.graph_builder.graph,
                mode=mode,
            )
            assert not result["results"]
    finally:
        engine.close()


def test_writer_reuses_interpreter_and_recovers_from_process_death(loaded_config, tmp_path: Path):
    from pheasant.sync.writer import Session

    config = tmp_path / "persistent.yaml"
    config.write_text(yaml.safe_dump(loaded_config.model_dump(mode="json")), encoding="utf-8")
    session = Session(str(config))
    request = {
        "source": "architecture-notes",
        "mode": "full",
        "full_scan": False,
        "depth": None,
        "payload": None,
    }
    try:
        first = session.run(request, 60, None)
        assert first["status"] == "ok", first
        second = session.run({**request, "mode": "incremental"}, 60, None)
        assert second["status"] == "ok", second
        assert first["writer_pid"] == second["writer_pid"]
        assert second["results"][0]["indexed_artifacts"] == 0
        session.process.kill()
        session.process.wait(timeout=5)
        third = session.run({**request, "mode": "incremental"}, 60, None)
        assert third["status"] == "ok", third
        assert third["writer_pid"] != first["writer_pid"]
        assert third["results"][0]["indexed_artifacts"] == 0
        removed = session.run({**request, "payload": {"operation": "delete_source"}}, 60, None)
        assert removed["status"] == "ok", removed
        assert removed["results"][0]["status"] == "removed"
        assert removed["writer_pid"] == third["writer_pid"]
    finally:
        session.stop()


def test_a_silent_sync_is_reported_by_what_it_was_doing_not_by_other_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from pheasant.sync import worker
    from pheasant.sync.writer import Session

    child = (
        "import json,sys\n"
        "rid=json.loads(sys.stdin.readline())['rid']\n"
        "print('other-page is a JavaScript application shell',file=sys.stderr,flush=True)\n"
        f"print(json.dumps({{'marker':{worker.PROGRESS_MARKER!r},'rid':rid,"
        "'phase':'embedding','detail':'llms-full.txt'}),flush=True)\n"
        "sys.stdin.read()\n"
    )
    config = tmp_path / "c.yaml"
    config.write_text("{}", encoding="utf-8")
    popen = subprocess.Popen
    monkeypatch.setattr(worker, "DEFAULT_INACTIVITY_TIMEOUT_S", 1.5)
    monkeypatch.setattr(
        "pheasant.sync.writer.subprocess.Popen",
        lambda _command, **options: popen([sys.executable, "-u", "-c", child], **options),
    )
    session = Session(str(config))
    try:
        report = session.run({"source": "docs", "mode": "full"}, 60, None)
    finally:
        session.stop()
    assert report["status"] == "timeout"
    assert "made no progress" in report["error"]
    assert "embedding llms-full.txt" in report["error"]
    assert "JavaScript" not in report["error"]
