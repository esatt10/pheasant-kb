"""A paused link consumer must never hold the broker acknowledgement open."""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

import pytest
import yaml

from pheasant.config.schema import PheasantConfig
from pheasant.persistence import commit_fence, reconcile_outbox
from pheasant.services import ServiceContext, visibility
from pheasant.sync.engine import SyncEngine
from pheasant.sync.queue import IndexTask, queue_from_config
from tests.test_indexer_failover import SOURCES, _config, _indexer, _snapshot, _wait_for

CONSUMER = textwrap.dedent(
    """
    import sys
    import time
    from pathlib import Path

    from pheasant.cli import _QueueDrainer, _OrchestrationSupervisor
    from pheasant.config.loader import load_config
    from pheasant.persistence.state_store import StateStore
    from pheasant.sync import link_recovery

    path, name, marker, stop = sys.argv[1:5]
    cfg = load_config(path)
    state = StateStore.from_config(cfg)
    pending = link_recovery.pending

    def gated(*args, **kwargs):
        return pending(*args, **kwargs) if Path(marker).exists() else None

    link_recovery.pending = gated
    consumer = _QueueDrainer(cfg, path)
    supervisor = _OrchestrationSupervisor(
        state, cfg.knowledge_base_id, watcher=None, scheduler=None,
        drainer=consumer, partitioned=True,
    )
    supervisor.start()
    try:
        while not Path(stop).exists():
            time.sleep(0.2)
    finally:
        supervisor.stop()
        state.close()
    """
)


def test_broker_drains_while_link_consumers_are_paused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PHEASANT_INDEPENDENT_LINKS", "1")
    raw = _config(tmp_path)
    raw["sync"]["concurrency"].update(index_lanes=4, live_lanes=1)
    config = PheasantConfig.model_validate(raw)
    path = tmp_path / "fleet.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    script = tmp_path / "consumer.py"
    script.write_text(CONSUMER, encoding="utf-8")
    engine = SyncEngine(config)
    state, kb = engine.state, config.knowledge_base_id
    queue = queue_from_config(config, state)
    children = []

    def shared() -> bool:
        holders = [row["owner"] for row in commit_fence.owners(state) if row["owner"]]
        return len(holders) == 256 and len(set(holders)) == 2

    def marks() -> list:
        return [commit_fence.watermark(state, kb, name) for name in SOURCES]

    try:
        for name in ("left", "right"):
            children.append(_indexer(script, path, name, tmp_path))
        _wait_for(shared, 90, "both owners to share all partitions")
        for source in SOURCES:
            commit_fence.issue(state)
            queue.publish(IndexTask(id=f"sync-{source}", source_id=source, mode="full"))
        _wait_for(lambda: queue.depth()["done"] == len(SOURCES), 150, "broker drain")
        before = marks()
        assert all(before)
        assert set(reconcile_outbox.lag(state, kb)["sources"]) == set(SOURCES)
        assert len(_snapshot(engine)["artifacts"]) == len(SOURCES) * 5
        # Keep both link consumers paused while a later edit overtakes the
        # backlog. Confirm the actual replacement from a separate reader.
        ctx = ServiceContext(config=config, state=state, searcher=None, engine=engine)
        token = visibility.issue(state, "alpha")
        assert not visibility.status(ctx, token)["visible"]
        (tmp_path / "ws" / "alpha" / "note0.md").write_text(
            "# Updated\n\nFastEditMarker links to [one](note1.md).\n", encoding="utf-8"
        )
        queue.publish(
            IndexTask(
                id="edit-alpha", source_id="alpha", mode="incremental", payload={"priority": "live"}
            )
        )
        _wait_for(lambda: queue.depth()["done"] == len(SOURCES) + 1, 60, "live edit")
        receipt = visibility.status(ctx, token)
        assert receipt["visible"] and receipt["links"]["catching_up"]
        assert state.rows(
            "SELECT 1 FROM chunks WHERE source_id=? AND text LIKE ?", ("alpha", "%FastEditMarker%")
        )
        assert marks()[1:] == before[1:]
        before = marks()
        (tmp_path / "marker").touch()
        _wait_for(lambda: not reconcile_outbox.lag(state, kb)["pending"], 120, "link drain")
        assert marks() == before
        assert queue.depth()["dead"] == 0
        linked = _snapshot(engine)
        for source in SOURCES:
            engine.sync_source(source, "full")
        assert _snapshot(engine) == linked
    finally:
        (tmp_path / "stop").touch()
        for child in children:
            try:
                child.wait(30)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        queue.close()
        engine.close()
