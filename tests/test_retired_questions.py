from __future__ import annotations

from pheasant.persistence import retired_tables
from pheasant.persistence.state_store import StateStore
from tests.conftest import seed_source


def _artifact(state: StateStore, name: str) -> None:
    state.execute(
        "INSERT INTO artifacts(id,source_id,type,path,relative_path,sha256) VALUES(?,?,?,?,?,?)",
        (name, "demo", "document", name, name, name),
    )


def test_a_new_region_has_no_question_tables_and_deletes_documents_without_them() -> None:
    state = StateStore()
    seed_source(state)
    try:
        assert retired_tables.present(state) == frozenset()
        _artifact(state, "a")
        assert state.delete_artifacts(["a"]) == 1
        state.delete_source("demo")
    finally:
        state.close()


def test_an_upgraded_region_drops_only_a_deleted_documents_quotes() -> None:
    state = StateStore()
    seed_source(state)
    try:
        for table in retired_tables.QUOTED_TABLES:
            state.execute(f"CREATE TABLE {table} (artifact_id TEXT, note TEXT)")
        for name in ("a", "b", "c"):
            _artifact(state, name)
            for table in retired_tables.QUOTED_TABLES:
                state.execute(f"INSERT INTO {table} VALUES(?, 'quoted text')", (name,))

        def held(table: str) -> set[str]:
            return {str(row["artifact_id"]) for row in state.rows(f"SELECT * FROM {table}")}

        state.delete_artifacts(["a"])
        assert all(held(table) == {"b", "c"} for table in retired_tables.QUOTED_TABLES)
        state.migrate()
        assert all(held(table) == {"b", "c"} for table in retired_tables.QUOTED_TABLES)
        state.delete_source("demo")
        assert all(held(table) == set() for table in retired_tables.QUOTED_TABLES)
    finally:
        state.close()
