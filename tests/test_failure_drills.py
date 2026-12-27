from __future__ import annotations

import os
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.persistence import pg_driver
from pheasant.sync.engine import SyncEngine
from pheasant.sync.queue import DONE, PENDING, IndexTask, drain, queue_from_config
from tests.conftest import make_nats_queue_settings


class Wire:
    def __init__(self, host: str, port: int) -> None:
        self.target = (host, port)
        self.up = True
        self.pause = 0.0
        self.pairs: list[tuple[socket.socket, socket.socket]] = []
        self.lock = threading.Lock()
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            if not self.up:
                client.close()
                continue
            try:
                server = socket.create_connection(self.target, 5)
            except OSError:
                client.close()
                continue
            with self.lock:
                self.pairs.append((client, server))
            for one, other in ((client, server), (server, client)):
                threading.Thread(target=self._carry, args=(one, other), daemon=True).start()

    def _carry(self, one: socket.socket, other: socket.socket) -> None:
        try:
            while data := one.recv(65536):
                if self.pause:
                    time.sleep(self.pause)
                other.sendall(data)
        except OSError:
            pass
        for end in (one, other):
            try:
                end.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def cut(self) -> None:
        self.up = False
        with self.lock:
            pairs, self.pairs = self.pairs, []
        for pair in pairs:
            for end in pair:
                try:
                    end.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                end.close()

    def mend(self) -> None:
        self.up = True

    def close(self) -> None:
        self.listener.close()
        self.cut()


def _through(url: str, default_port: int) -> tuple[Wire, str]:
    parts = urlsplit(url)
    wire = Wire(str(parts.hostname), parts.port or default_port)
    login = f"{parts.netloc.rsplit('@', 1)[0]}@" if "@" in parts.netloc else ""
    return wire, urlunsplit(parts._replace(netloc=f"{login}127.0.0.1:{wire.port}"))


@pytest.fixture
def wires() -> Iterator[list[Wire]]:
    held: list[Wire] = []
    yield held
    for wire in held:
        wire.close()


def _config(root: Path, queue: dict[str, Any] | None = None, files: int = 40) -> PheasantConfig:
    folder = root / "ws" / "notes"
    folder.mkdir(parents=True)
    for number in range(files):
        (folder / f"note{number}.md").write_text(
            f"# Owl {number}\n\nThe owl in barn {number}; "
            f"see [next](note{(number + 1) % files}.md).\n",
            encoding="utf-8",
        )
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "drill",
                "defaults": "standalone",
                "state_path": str(root / "state"),
                "exports_path": str(root / "exports"),
                "workspace_root": str(root),
            },
            "storage": {"graph_snapshots": False},
            "sync": {"queue": queue or {}},
            "sources": [{"name": "notes", "type": "document_folder", "path": str(folder)}],
        }
    )


def _held(engine: SyncEngine) -> dict[str, Any]:
    kb = engine.config.knowledge_base_id
    rows = engine.graph_store.rows
    stored = engine.state.rows(
        "SELECT node_fold, edge_fold FROM graph_generations WHERE kb_id=?", (kb,)
    )[0]
    assert rows.counts(kb) == rows.recount(kb)
    assert rows.recompute_folds(kb) == {
        "node_fold": stored["node_fold"],
        "edge_fold": stored["edge_fold"],
    }
    return {
        "artifacts": sorted(r["id"] for r in engine.state.rows("SELECT id FROM artifacts")),
        "chunks": sorted(r["id"] for r in engine.state.rows("SELECT id FROM chunks")),
        "searched": sorted(
            r["chunk_id"] for r in engine.state.rows("SELECT chunk_id FROM chunks_fts")
        ),
        "nodes": sorted(node for node, _attrs in rows.iter_nodes(kb)),
        "edges": sorted(
            (source, target, str(attrs.get("type")))
            for (source, target), keyed in rows.iter_edges(kb)
            for attrs in keyed.values()
        ),
    }


def _until(said, seconds: float, what: str) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if said():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


@pytest.mark.parametrize("how", ["terminated", "unreachable"])
def test_losing_the_database_mid_sync_loses_and_duplicates_nothing(
    tmp_path, monkeypatch, wires, how
) -> None:
    direct = os.environ["PHEASANT_DATABASE_URL"]
    wire, address = _through(direct, 5432)
    wires.append(wire)
    monkeypatch.setenv("PHEASANT_DATABASE_URL", address)
    engine = SyncEngine(_config(tmp_path))
    wire.pause = 0.005
    outcome: list[Any] = []

    def sync() -> None:
        try:
            outcome.append(engine.sync_source("notes", "incremental"))
        except Exception as exc:  # noqa: BLE001 - a refused sync is one honest outcome
            outcome.append(exc)

    with pg_driver.connect(direct, autocommit=True, scoped=False) as admin:

        def landed() -> int:
            return int(admin.execute("SELECT count(*) FROM artifacts").rows[0][0])

        worker = threading.Thread(target=sync)
        worker.start()
        _until(lambda: landed() > 3 or outcome, 60, "the sync to commit something")
        reached = landed()
        wire.pause = 0.0
        if how == "terminated":
            admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname=current_database() AND pid<>pg_backend_pid()"
            )
        else:
            wire.cut()
            time.sleep(1.0)
            wire.mend()
        worker.join(100)
    assert not worker.is_alive()
    assert reached < 40, "the sync finished before the drill reached it"
    try:
        result = engine.sync_source("notes", "incremental")
        assert str(result.status) in {"healthy", "completed", "success"}, result
        after = _held(engine)
        assert len(after["artifacts"]) == 40
        assert after["searched"] == after["chunks"]
        engine.sync_source("notes", "full")
        assert _held(engine) == after
    finally:
        engine.close()


def test_losing_the_broker_delays_work_and_drops_none(tmp_path, wires) -> None:
    settings = make_nats_queue_settings()
    wire, address = _through(settings["nats_servers"][0], 4222)
    wires.append(wire)
    config = _config(tmp_path, settings | {"nats_servers": [address]}, files=4)
    engine = SyncEngine(config)
    queue = queue_from_config(config, engine.state)
    try:
        queue.publish(IndexTask(id="idx-before", source_id="notes", mode="incremental"))
        assert queue.depth()[PENDING] == 1
        wire.cut()
        with pytest.raises(Exception):  # noqa: B017 - any refusal, never a zero depth
            queue.depth()
        with pytest.raises(Exception):  # noqa: B017 - a lost publish must be heard
            queue.publish(IndexTask(id="idx-during", source_id="notes", mode="full"))
        assert engine.state.rows("SELECT 1 FROM sources LIMIT 1") is not None
        wire.mend()

        def back() -> bool:
            try:
                return queue.depth()[PENDING] == 1
            except Exception:  # noqa: BLE001 - still reconnecting
                return False

        _until(back, 60, "the broker to answer again")
        queue.publish(IndexTask(id="idx-after", source_id="notes", mode="full"))
        _until(
            lambda: (
                drain(queue, engine.apply_index_task, max_tasks=1, visibility_seconds=30)
                or queue.depth()[DONE] >= 2
            ),
            60,
            "the held task to run",
        )
        _until(
            lambda: (
                queue.depth()[PENDING] == 0
                or drain(queue, engine.apply_index_task, max_tasks=1, visibility_seconds=30) is None
            ),
            30,
            "the queue to empty",
        )
        assert len(_held(engine)["artifacts"]) == 4
    finally:
        queue.close()
        engine.close()
