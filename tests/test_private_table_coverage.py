from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from pheasant.persistence import private_scope, workspace_scope
from pheasant.persistence.backends import PostgresBackend
from pheasant.persistence.state_store import StateStore

CONTENT_COLUMNS = ("source_id", "artifact_id", "chunk_id")


@pytest.fixture()
def store(fresh_database: Any) -> Iterator[StateStore]:
    workspace_scope.configure("region-kb", enforced=True)
    state = StateStore(
        backend=PostgresBackend(fresh_database(), pool_size=2),
        lexical_index="pg_textsearch",
    )
    try:
        state.migrate()
        yield state
    finally:
        workspace_scope.configure("", enforced=False)
        state.backend.close()


def test_every_table_naming_content_is_policied_or_metadata_only(store: StateStore) -> None:
    rows = store.rows(
        "SELECT DISTINCT c.table_name AS t FROM information_schema.columns c "
        "JOIN pg_class k ON k.relname = c.table_name AND k.relkind IN ('r', 'p') "
        "WHERE c.table_schema = current_schema() AND c.column_name = ANY(?) "
        "AND NOT k.relispartition",
        (list(CONTENT_COLUMNS),),
    )
    tables = {str(r["t"]) for r in rows}
    policied = set(private_scope.scoped_tables(store))
    assert private_scope.NOT_YET_POLICIED == {}
    unaccounted = sorted(tables - policied - set(private_scope.METADATA_ONLY))
    assert unaccounted == [], (
        "each table carrying content must get the pheasant_private policy "
        "(private_scope.scoped_tables) or be named in private_scope.METADATA_ONLY with "
        f"what it holds: {unaccounted}"
    )


def test_every_policied_table_really_carries_the_restrictive_policy(store: StateStore) -> None:
    present = {
        str(r["tablename"])
        for r in store.rows(
            "SELECT tablename FROM pg_policies WHERE policyname = ? AND permissive = 'RESTRICTIVE'",
            (private_scope.POLICY,),
        )
    }
    forced = {
        str(r["relname"])
        for r in store.rows("SELECT relname FROM pg_class WHERE relforcerowsecurity")
    }
    tables = set(private_scope.scoped_tables(store))
    assert set(private_scope.ARTIFACT_TABLES) <= tables
    assert sorted(tables - present) == []
    assert sorted(tables - forced) == []


def test_partitions_carry_the_policy_too(store: StateStore) -> None:
    parts = store.rows(
        "SELECT c.relname AS name FROM pg_inherits i JOIN pg_class c ON c.oid=i.inhrelid "
        "WHERE i.inhparent = 'chunks_fts'::regclass"
    )
    policied = {
        str(r["tablename"])
        for r in store.rows(
            "SELECT tablename FROM pg_policies WHERE policyname = ?", (private_scope.POLICY,)
        )
    }
    assert parts and {str(p["name"]) for p in parts} <= policied


def test_the_migration_is_idempotent_and_reversible(store: StateStore) -> None:
    before = store.rows(
        "SELECT count(*) AS n FROM pg_policies WHERE policyname = ?", (private_scope.POLICY,)
    )[0]["n"]
    store.migrate()
    again = store.rows(
        "SELECT count(*) AS n FROM pg_policies WHERE policyname = ?", (private_scope.POLICY,)
    )[0]["n"]
    assert before == again and int(before) > 0
    workspace_scope.configure("region-kb", enforced=False)
    private_scope.migrate(store)
    assert (
        store.rows(
            "SELECT count(*) AS n FROM pg_policies WHERE policyname = ?", (private_scope.POLICY,)
        )[0]["n"]
        == 0
    )


def test_a_retired_table_an_upgraded_region_still_holds_stays_policied(store: StateStore) -> None:
    for table in private_scope.RETIRED_ARTIFACT_TABLES:
        store.execute(f"CREATE TABLE {table} (artifact_id TEXT, note TEXT)")
    with workspace_scope.pool(), workspace_scope.system():
        private_scope.migrate(store)
    policied = {
        str(r["tablename"])
        for r in store.rows(
            "SELECT tablename FROM pg_policies WHERE policyname = ? AND permissive = 'RESTRICTIVE'",
            (private_scope.POLICY,),
        )
    }
    assert set(private_scope.RETIRED_ARTIFACT_TABLES) <= policied
