from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.persistence.backends import PostgresBackend
from pheasant.sync.engine import SyncEngine


@contextmanager
def _rows_read(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, int]]]:
    seen: list[tuple[str, int]] = []
    run = PostgresBackend._run

    def counted(self, conn, sql, params):
        found = run(self, conn, sql, params)
        seen.append((" ".join(sql.split()), len(found)))
        return found

    with monkeypatch.context() as patch:
        patch.setattr(PostgresBackend, "_run", counted)
        yield seen


def _corpus(root: Path, files: int) -> PheasantConfig:
    workspace = root / "ws"
    workspace.mkdir(parents=True)
    for n in range(files):
        (workspace / f"doc{n}.md").write_bytes(
            f"# Doc {n}\n\nThe gateway of part {n}.\n\n[next](doc{(n + 1) % files}.md)\n".encode()
        )
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "bounds",
                "defaults": "standalone",
                "state_path": str(root / "state"),
                "workspace_root": str(workspace),
                "exports_path": str(root / "exports"),
            },
            "storage": {"graph_snapshots": False, "row_security": True},
            "sources": [
                {
                    "name": "docs",
                    "type": "document_folder",
                    "path": str(workspace),
                    "include": ["**/*.md"],
                }
            ],
        }
    )


def _edit(config: PheasantConfig, text: str) -> None:
    path = Path(config.sources[0].path) / "doc3.md"
    path.write_bytes(path.read_bytes() + f"\n{text}\n".encode())


def test_a_repeated_sync_reads_rows_for_the_change_not_the_source(tmp_path, monkeypatch) -> None:
    config = _corpus(tmp_path, 60)
    engine = SyncEngine(config, defer_persisted_graph_load=True)
    try:
        engine.sync_source("docs", "full")
        engine.sync_source("docs", "incremental")
        with _rows_read(monkeypatch) as unchanged:
            engine.sync_source("docs", "incremental")
        assert sum(n for _sql, n in unchanged) < 60, unchanged
        assert len(unchanged) < 60

        _edit(config, "The turbine budget moved.")
        with _rows_read(monkeypatch) as changed:
            assert engine.sync_source("docs", "incremental").indexed_artifacts == 1
        assert max(n for _sql, n in changed) < 60, max(changed, key=lambda row: row[1])
    finally:
        engine.close()


def test_a_fresh_writer_does_not_fetch_links_it_already_read(tmp_path, monkeypatch) -> None:
    config = _corpus(tmp_path, 60)
    first = SyncEngine(config, defer_persisted_graph_load=True)
    first.sync_source("docs", "full")
    first.close()

    _edit(config, "The turbine budget moved.")
    fresh = SyncEngine(config, defer_persisted_graph_load=True)
    try:
        with _rows_read(monkeypatch) as seen:
            assert fresh.sync_source("docs", "incremental").indexed_artifacts == 1
        pairs = [
            n for sql, n in seen if sql.startswith("SELECT * FROM graph_edges WHERE (kb_id=? AND")
        ]
        assert sum(pairs) < 20, pairs
    finally:
        fresh.close()
