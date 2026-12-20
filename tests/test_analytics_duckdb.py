from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.sync.engine import SyncEngine

duckdb = pytest.importorskip("duckdb", reason="the analytics extra is not installed")

from pheasant import analytics  # noqa: E402

CORPUS = {
    "README.md": "# Gateway service\n\nThe deployment gateway rotates credentials nightly.\n",
    "runbook.md": "# Runbook\n\n## Restarts\n\nThe gateway restarts nightly at 03:00 UTC.\n",
    "src/app.py": (
        "def rotate_credentials(gateway: str) -> bool:\n"
        "    return True\n"
        "\n"
        "\n"
        "class Gateway:\n"
        "    def restart(self) -> None:\n"
        "        pass\n"
    ),
}


@pytest.fixture()
def exported(tmp_path: Path) -> Any:
    workspace = tmp_path / "workspace"
    for name, body in CORPUS.items():
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "duck-kb",
                "state_path": str(tmp_path / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(tmp_path / "exports"),
            },
            "storage": {"graph_snapshots": False},
            "sources": [
                {
                    "name": "docs",
                    "type": "repository",
                    "path": str(workspace),
                    "include": ["**/*.md", "**/*.py"],
                }
            ],
        }
    )
    engine = SyncEngine(config)
    engine.sync_all("full")
    out = tmp_path / "out"
    analytics.export_parquet(
        engine.state,
        out_dir=out,
        kb_id=engine.config.knowledge_base_id,
        graph=engine.graph_builder.graph,
        tables=list(analytics.EXPORTABLE),
    )
    yield engine, out
    engine.close()


def test_every_exportable_table_produces_a_parquet_file_with_the_declared_columns(
    exported: Any,
) -> None:
    engine, out = exported
    assert set(analytics.EXPORTABLE) >= set(analytics.DEFAULT_TABLES)
    files = analytics.parquet_files(out)
    schema = analytics.export_schema(engine.state)
    assert set(schema) == set(analytics.EXPORTABLE)
    for table in analytics.EXPORTABLE:
        assert table in files, f"{table} was not exported"
        columns, _ = analytics.query(out, f"SELECT * FROM {table}", limit=1)
        assert columns == [column["name"] for column in schema[table]["columns"]]


def test_exported_row_counts_match_the_state_store_for_indexed_tables(exported: Any) -> None:
    engine, out = exported
    for table in ("artifacts", "chunks", "sources"):
        expected = int(engine.state.rows(f"SELECT count(*) AS n FROM {table}")[0]["n"])
        _, rows = analytics.query(out, f"SELECT COUNT(*) FROM {table}")
        assert rows[0][0] == expected > 0


def test_select_with_a_filter_returns_the_expected_rows(exported: Any) -> None:
    _, out = exported
    _, rows = analytics.query(
        out, "SELECT relative_path FROM artifacts WHERE relative_path LIKE '%.md' ORDER BY 1"
    )
    assert [row[0] for row in rows] == ["README.md", "runbook.md"]


def test_join_across_exported_tables_returns_chunks_with_their_artifact_path(
    exported: Any,
) -> None:
    _, out = exported
    _, rows = analytics.query(
        out,
        "SELECT DISTINCT a.relative_path FROM chunks c "
        "JOIN artifacts a ON a.id = c.artifact_id ORDER BY 1",
    )
    assert [row[0] for row in rows] == ["README.md", "runbook.md", "src/app.py"]


def test_aggregate_counts_artifacts_by_extension(exported: Any) -> None:
    _, out = exported
    _, rows = analytics.query(
        out,
        "SELECT regexp_extract(relative_path, '[^.]+$') AS ext, COUNT(*) "
        "FROM artifacts GROUP BY 1 ORDER BY 1",
    )
    assert rows == [("md", 2), ("py", 1)]


def test_cte_select_is_allowed(exported: Any) -> None:
    _, out = exported
    _, rows = analytics.query(
        out, "WITH a AS (SELECT COUNT(*) AS n FROM artifacts) SELECT n FROM a"
    )
    assert rows == [(3,)]


def test_limit_wraps_the_statement(exported: Any) -> None:
    _, out = exported
    _, rows = analytics.query(out, "SELECT * FROM chunks", limit=1)
    assert len(rows) == 1


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO artifacts SELECT * FROM artifacts",
        "UPDATE artifacts SET relative_path = 'x'",
        "DELETE FROM artifacts",
        "CREATE TABLE t AS SELECT 1",
        "CREATE TABLE t (a INTEGER)",
        "DROP TABLE artifacts",
        "DROP VIEW artifacts",
        "ALTER TABLE artifacts ADD COLUMN z INTEGER",
        "ATTACH 'other.duckdb' AS other",
        "COPY (SELECT 1) TO 'leak.csv'",
        "COPY artifacts TO 'leak.parquet'",
        "CREATE VIEW v AS SELECT 1",
        "PRAGMA threads=1",
        "SET memory_limit='1GB'",
        "SELECT 1; DROP VIEW artifacts",
        "SELECT 1; INSERT INTO artifacts SELECT * FROM artifacts",
        "WITH a AS (SELECT 1 AS n) INSERT INTO artifacts SELECT * FROM artifacts",
        "WITH a AS (SELECT 1 AS n) CREATE TABLE t AS SELECT * FROM a",
        "EXPORT DATABASE 'dump'",
    ],
)
def test_write_and_ddl_statements_are_refused(exported: Any, statement: str) -> None:
    _, out = exported
    with pytest.raises(analytics.QueryError):
        analytics.query(out, statement)
    assert not (Path.cwd() / "leak.csv").exists()
    assert not (Path.cwd() / "leak.parquet").exists()
    _, rows = analytics.query(out, "SELECT COUNT(*) FROM artifacts")
    assert rows == [(3,)]


def test_a_refused_write_leaves_the_export_directory_unchanged(exported: Any) -> None:
    _, out = exported
    before = sorted(path.name for path in out.iterdir())
    for statement in ("COPY artifacts TO 'leak.csv'", "CREATE TABLE t AS SELECT 1"):
        with pytest.raises(analytics.QueryError):
            analytics.query(out, statement)
    assert sorted(path.name for path in out.iterdir()) == before


def test_a_malformed_statement_raises_the_query_error(exported: Any) -> None:
    _, out = exported
    with pytest.raises(analytics.QueryError):
        analytics.query(out, "SELEC nonsense")
