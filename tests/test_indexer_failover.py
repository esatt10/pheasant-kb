"""Kill an indexer mid-commit: nothing lost, nothing written twice.

The Phase 2 gate. Two real indexer *processes* over one Postgres and one
JetStream stream. The first claims a sync and is killed (``SIGKILL``-style,
no ``finally`` runs) while its graph commit's transaction is open; the second
finds its member row stale, takes over every partition with a bumped epoch,
gets the unacknowledged task back from the broker, and finishes it.

Then the region is compared with itself rebuilt: a ``full`` sync of every
source in this process must change no artifact, chunk, node or edge id, the
maintained graph counts and XOR folds must equal a full rescan, and every
token numbered before its sync was published must be searchable.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

import yaml

from pheasant.config.schema import PheasantConfig
from pheasant.persistence import commit_fence
from pheasant.services import visibility
from pheasant.sync.engine import SyncEngine
from pheasant.sync.queue import DONE, INFLIGHT, PENDING, IndexTask, queue_from_config
from tests.conftest import make_nats_queue_settings

SOURCES = ("alpha", "beta", "gamma", "delta")

INDEXER = textwrap.dedent(
    """
    import sys, time
    from pathlib import Path

    from pheasant.config.loader import load_config
    from pheasant.persistence.graph_rows import GraphRowStore
    from pheasant.sync.engine import SyncEngine
    from pheasant.sync.locks import SourceLease
    from pheasant.sync.partitions import PartitionOwnership
    from pheasant.sync.queue import drain, queue_from_config

    config_path, name, marker, stop = sys.argv[1:5]
    pause = name == "first"
    # A dead holder's source lease and member row age out in seconds, not 45.
    SourceLease.__init__.__kwdefaults__["stale_after_s"] = 3.0

    if pause:
        real = GraphRowStore._fold

        def held_open(self, *args, **kwargs):
            # Inside the commit's transaction, after its deletes and inserts:
            # say so, then wait to be killed.
            Path(marker).write_text("in-commit", encoding="utf-8")
            time.sleep(600)
            return real(self, *args, **kwargs)

        GraphRowStore._fold = held_open

    config = load_config(config_path)
    engine = SyncEngine(config)
    queue = queue_from_config(config, engine.state)
    ownership = PartitionOwnership(
        engine.state, name, heartbeat_seconds=0.5, lease_seconds=3.0, busy=queue.busy
    )
    ownership.step()
    queue.ownership = ownership
    ownership.start()
    while not Path(stop).exists():
        drain(queue, engine.apply_index_task, max_tasks=1, visibility_seconds=30)
        time.sleep(0.2)
    ownership.stop()
    queue.close()
    engine.close()
    """
)


def _config(root: Path) -> dict[str, Any]:
    workspace = root / "ws"
    for source in SOURCES:
        folder = workspace / source
        folder.mkdir(parents=True)
        for index in range(5):
            other = SOURCES[(SOURCES.index(source) + 1) % len(SOURCES)]
            (folder / f"note{index}.md").write_text(
                f"# {source} {index}\n\nAbout {source} item {index}; see "
                f"[next](note{(index + 1) % 5}.md) and the {other} notes.\n",
                encoding="utf-8",
            )
    return {
        "pheasant": {
            "name": "failover",
            "defaults": "standalone",
            "state_path": str(root / "state"),
            "exports_path": str(root / "exports"),
            "workspace_root": str(root),
        },
        "storage": {"graph_snapshots": False},
        "sync": {
            "queue": make_nats_queue_settings(),
            "concurrency": {"lock_timeout_seconds": 60},
        },
        "sources": [
            {"name": source, "type": "document_folder", "path": str(workspace / source)}
            for source in SOURCES
        ],
    }


def _indexer(script: Path, config: Path, name: str, root: Path) -> subprocess.Popen:
    env = dict(os.environ)
    src = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [src, env.get("PYTHONPATH")]))
    log = (root / f"{name}.log").open("w", encoding="utf-8")
    return subprocess.Popen(
        [sys.executable, str(script), str(config), name, str(root / "marker"), str(root / "stop")],
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )


def _snapshot(engine: SyncEngine) -> dict[str, Any]:
    kb = engine.config.knowledge_base_id
    rows = engine.graph_store.rows
    edges: list[tuple[str, str, str]] = []
    for (source, target), keyed in rows.iter_edges(kb):
        edges.extend((source, target, str(attrs.get("type"))) for attrs in keyed.values())
    return {
        "artifacts": sorted(r["id"] for r in engine.state.rows("SELECT id FROM artifacts")),
        "chunks": sorted(r["id"] for r in engine.state.rows("SELECT id FROM chunks")),
        "nodes": sorted(node for node, _attrs in rows.iter_nodes(kb)),
        "edges": sorted(edges),
    }


def _wait_for(predicate, seconds: float, what: str) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.25)
    raise AssertionError(f"timed out waiting for {what}")


def test_killing_an_indexer_mid_commit_loses_and_duplicates_nothing(tmp_path: Path) -> None:
    raw = _config(tmp_path)
    config_path = tmp_path / "pheasant.yaml"
    config_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    script = tmp_path / "indexer.py"
    script.write_text(INDEXER, encoding="utf-8")
    config = PheasantConfig.model_validate(raw)
    engine = SyncEngine(config)
    first = second = None
    try:
        queue = queue_from_config(config, engine.state)
        tokens = {}
        for source in SOURCES:
            tokens[source] = visibility.issue(engine.state, source)
            queue.publish(IndexTask(id=f"idx-{source}", source_id=source, mode="full"))

        first = _indexer(script, config_path, "first", tmp_path)
        _wait_for((tmp_path / "marker").exists, 120, "the first indexer to open a commit")
        held = commit_fence.owners(engine.state)
        epochs_before = {row["partition"]: row["epoch"] for row in held}
        first.kill()  # no finally, no release: the transaction dies with the socket
        first.wait(30)

        second = _indexer(script, config_path, "second", tmp_path)

        def drained() -> bool:
            depth = queue.depth()
            return depth[PENDING] == 0 and depth[INFLIGHT] == 0 and depth[DONE] >= len(SOURCES)

        _wait_for(drained, 200, "the second indexer to drain every task")
        (tmp_path / "stop").write_text("", encoding="utf-8")
        second.wait(60)
        queue.close()

        owners = commit_fence.owners(engine.state)
        moved = [row for row in owners if row["partition"] in epochs_before]
        assert moved and all(row["epoch"] > epochs_before[row["partition"]] for row in moved)

        kb = engine.config.knowledge_base_id
        for source, token in tokens.items():
            mark = commit_fence.watermark(engine.state, kb, source)
            assert mark is not None and mark["seq"] >= token["seq"], source

        rows = engine.graph_store.rows
        assert rows.counts(kb) == rows.recount(kb)
        stored = engine.state.rows(
            "SELECT node_fold, edge_fold FROM graph_generations WHERE kb_id=?", (kb,)
        )[0]
        assert rows.recompute_folds(kb) == {
            "node_fold": stored["node_fold"],
            "edge_fold": stored["edge_fold"],
        }

        after_failover = _snapshot(engine)
        assert len(after_failover["artifacts"]) == 5 * len(SOURCES)
        assert len(set(after_failover["edges"])) == len(after_failover["edges"])
        for source in SOURCES:
            engine.sync_source(source, "full")
        assert _snapshot(engine) == after_failover
    finally:
        for process in (first, second):
            if process is not None and process.poll() is None:
                process.kill()
        engine.close()
