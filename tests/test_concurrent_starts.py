from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pheasant.persistence import pg_driver, workspace_scope
from pheasant.persistence.backends import SCHEMA_LOCK_KEY, PostgresBackend
from pheasant.persistence.derived_indexes import EDGE_TYPE_INDEX
from pheasant.persistence.graph_candidates import edge_types
from pheasant.persistence.graph_rows import GraphRowStore
from pheasant.persistence.state_store import StateStore

ROLES = ("api", "graph", "indexer", "logger")
READY_SECONDS = 60
SOURCE = Path(__file__).resolve().parents[1] / "src"

STARTING = """
import sys, time
from pheasant.persistence.backends import PostgresBackend
from pheasant.persistence.state_store import StateStore
store = StateStore(backend=PostgresBackend(sys.argv[1], pool_size=2), lexical_index="pg_textsearch")
print("waiting", flush=True)
sys.stdin.readline()
store.migrate()
print("ready", flush=True)
store.close()
"""


@pytest.fixture()
def populated(fresh_database: Any) -> Iterator[StateStore]:
    workspace_scope.configure("region", enforced=False)
    dsn = fresh_database()
    store = StateStore(backend=PostgresBackend(dsn, pool_size=6), lexical_index="pg_textsearch")
    try:
        store.migrate()
        store.execute(
            "INSERT INTO graph_edges(kb_id, source, target, type, seq, attrs, digest) "
            "SELECT 'region', 'a' || g, 'b' || g, (ARRAY['calls', 'imports'])[1 + g % 2], 0, "
            "'{}', 'x' FROM generate_series(1, 20000) g"
        )
        store.execute(f"DROP INDEX IF EXISTS {EDGE_TYPE_INDEX}")
        store.execute("DELETE FROM pheasant_schema_meta WHERE key = 'graph_edge_types_v1'")
        yield store
    finally:
        workspace_scope.configure("", enforced=False)
        store.close()


def _indexes(store: StateStore) -> list[tuple[str, bool]]:
    rows = store.rows(
        "SELECT i.relname AS name, x.indisvalid AS ok FROM pg_index x "
        "JOIN pg_class i ON i.oid = x.indexrelid JOIN pg_class t ON t.oid = x.indrelid "
        "WHERE t.relname = 'graph_edges' AND pg_get_indexdef(x.indexrelid) LIKE '%(kb_id, type)'"
    )
    return [(str(row["name"]), bool(row["ok"])) for row in rows]


def _leave_invalid(store: StateStore) -> None:
    store.execute(f"CREATE INDEX {EDGE_TYPE_INDEX} ON graph_edges(kb_id, type)")
    store.execute(
        "UPDATE pg_index SET indisvalid = false WHERE indexrelid = to_regclass(?)",
        (EDGE_TYPE_INDEX,),
    )


def _older_writer(dsn: str, stop: threading.Event) -> None:
    with pg_driver.connect(dsn) as conn:
        written = 0
        while not stop.is_set():
            conn.execute(
                "INSERT INTO graph_edges(kb_id, source, target, type, seq, attrs, digest) "
                "VALUES('region', $1, 'z', 'calls', 0, '{}', 'x') ON CONFLICT DO NOTHING",
                (f"writer{written}",),
            )
            time.sleep(0.05)
            conn.commit()
            written += 1


def _start_together(dsn: str) -> tuple[list[float], list[str]]:
    started = [
        subprocess.Popen(
            [sys.executable, "-c", STARTING, dsn],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env={**os.environ, "PYTHONPATH": os.environ.get("PHEASANT_TEST_SRC", str(SOURCE))},
        )
        for _role in ROLES
    ]
    try:
        for process in started:
            assert process.stdout.readline().strip() == "waiting"
        began, seconds, said = time.monotonic(), [], []
        for process in started:
            process.stdin.write("go\n")
            process.stdin.flush()
        for process in started:
            left = max(0.1, READY_SECONDS - (time.monotonic() - began))
            out, _ = process.communicate(timeout=left)
            seconds.append(time.monotonic() - began)
            said.append(out)
        return seconds, said
    finally:
        for process in started:
            process.kill()


@pytest.mark.parametrize("leftover", [False, True])
def test_every_role_starts_beside_an_older_writer_and_one_index_is_built(
    populated: StateStore, leftover: bool
) -> None:
    if leftover:
        _leave_invalid(populated)
    dsn = populated.backend.dsn
    stop = threading.Event()
    writer = threading.Thread(target=_older_writer, args=(dsn, stop), daemon=True)
    writer.start()
    try:
        seconds, said = _start_together(dsn)
        assert all("ready" in out for out in said), said
        assert _indexes(populated) == ([(EDGE_TYPE_INDEX, False)] if leftover else [])
        assert edge_types(GraphRowStore(populated), "region") == ("calls", "imports")

        from pheasant.sync.index_builder import DONE, LATER, IndexBuilder

        outcomes: list[str] = []
        elected = [
            threading.Thread(target=lambda: outcomes.append(IndexBuilder(populated).pass_once()))
            for _ in range(3)
        ]
        for one in elected:
            one.start()
        for one in elected:
            one.join(60)
        assert DONE in outcomes and set(outcomes) <= {DONE, LATER}
    finally:
        stop.set()
        writer.join(10)
    assert _indexes(populated) == [(EDGE_TYPE_INDEX, True)]
    assert edge_types(GraphRowStore(populated), "region") == ("calls", "imports")


def test_a_build_gives_way_to_a_process_that_starts(populated: StateStore) -> None:
    from pheasant.sync.index_builder import DONE, LATER, IndexBuilder

    dsn = populated.backend.dsn
    held = pg_driver.connect(dsn)
    held.execute("INSERT INTO graph_edges VALUES('region','q','r','calls',0,NULL,'{}','x')")
    outcome: list[str] = []
    building = threading.Thread(target=lambda: outcome.append(IndexBuilder(populated).pass_once()))
    building.start()
    deadline = time.monotonic() + 20
    while not _indexes(populated) and time.monotonic() < deadline:
        time.sleep(0.05)
    starting = pg_driver.connect(dsn, autocommit=True)
    try:
        starting.execute("SELECT pg_advisory_lock($1)", (SCHEMA_LOCK_KEY,))
        building.join(15)
        assert outcome == [LATER]
        assert IndexBuilder(populated).pass_once() == LATER
    finally:
        starting.close()
        held.rollback()
        held.close()
    assert IndexBuilder(populated).pass_once() == DONE
    assert _indexes(populated) == [(EDGE_TYPE_INDEX, True)]


@pytest.mark.parametrize("enforced", [False, True])
def test_a_repeat_start_waits_for_no_writer(populated: StateStore, enforced: bool) -> None:
    dsn = populated.backend.dsn
    workspace_scope.configure("region", enforced=enforced)
    populated.migrate()
    with pg_driver.connect(dsn) as writer:
        tables = writer.query(
            "SELECT quote_ident(relname) FROM pg_class WHERE relkind IN ('r', 'p') "
            "AND relnamespace = 'public'::regnamespace"
        ).fetchall()
        writer.execute(f"LOCK TABLE {', '.join(name for (name,) in tables)} IN ROW EXCLUSIVE MODE")
        again = StateStore(
            backend=PostgresBackend(f"{dsn}?options=-c%20lock_timeout%3D2000", pool_size=2),
            lexical_index="pg_textsearch",
        )
        try:
            assert again.rows("SHOW lock_timeout")[0]["lock_timeout"] == "2s"
            again.migrate()
        finally:
            again.close()
