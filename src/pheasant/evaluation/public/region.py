from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import pg_driver
from pheasant.services.retrieval import SearchRequest, search
from pheasant.sync import connector_registry
from pheasant.sync.connectors import ConnectorItem, ConnectorPayload, SourceConnector

SOURCE = "docs"
KEY = "PHEASANT_BENCHMARK_LOCAL_KEY"
SHARED = "benchmark_shared_folder"
VECTOR_STORE = {"resident": True}
PARTS = {"words": "text", "vectors": "vector", "graph": "graph", "mixed": "hybrid"}


class SharedFolder(SourceConnector):
    connector_type = SHARED
    complete_listing = True
    readers: dict[str, dict[str, list[str]]] = {}

    def list_items(self) -> list[ConnectorItem]:
        folder = Path(self.source.path)
        allowed = self.readers.get(str(folder), {})
        return [
            ConnectorItem(
                identity=f"{SHARED}:{self.source.name}:{path.name}",
                relative_path=path.name,
                uri=f"{SHARED}://{path.name}",
                mime_type="text/markdown",
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                metadata={"acl": {"allow": allowed.get(path.name, [])}},
            )
            for path in sorted(folder.iterdir())
        ]

    def read_item(self, item: ConnectorItem) -> ConnectorPayload:
        content = (Path(self.source.path) / item.relative_path).read_bytes()
        return ConnectorPayload(item=item, content=content, mime_type="text/markdown")


class Region:
    def __init__(self, tools: PheasantTools, folder: Path) -> None:
        self.tools = tools
        self.folder = folder

    def sync(self, mode: str) -> float:
        started = time.perf_counter()
        self.tools.engine.sync_source(SOURCE, mode)
        return round(time.perf_counter() - started, 1)

    def size(self) -> dict[str, int]:
        rows = self.tools.state.rows(
            "SELECT (SELECT COUNT(*) FROM artifacts) AS documents, "
            "(SELECT COUNT(*) FROM chunks) AS passages"
        )
        return {name: int(rows[0][name]) for name in ("documents", "passages")}

    def postgres(self) -> str:
        rows = self.tools.state.rows("SELECT current_setting('server_version') AS version")
        return str(rows[0]["version"]).split()[0]

    def search(
        self, text: str, part: str, *, limit: int = 50, person: str | None = None
    ) -> list[dict[str, Any]]:
        request = SearchRequest(query=text, mode=PARTS[part], max_results=limit, principal=person)
        return search(self.tools.services, request)["results"]

    def ranked(self, text: str, part: str) -> list[str]:
        return document_names(self.search(text, part))


def document_names(hits: Sequence[dict[str, Any]]) -> list[str]:
    names = (str(hit.get("relative_path") or hit.get("path") or "") for hit in hits)
    return list(dict.fromkeys(name for name in names if name))


@contextmanager
def _database(admin_dsn: str) -> Iterator[str]:
    name = f"pheasant_benchmark_{uuid.uuid4().hex[:10]}"
    with pg_driver.connect(admin_dsn, autocommit=True, scoped=False) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    variable = f"PHEASANT_BENCHMARK_{name.rsplit('_', 1)[-1].upper()}"
    os.environ[variable] = urlunsplit(urlsplit(admin_dsn)._replace(path=f"/{name}"))
    try:
        yield variable
    finally:
        os.environ.pop(variable, None)
        with pg_driver.connect(admin_dsn, autocommit=True, scoped=False) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _config(
    root: Path,
    docs: Path,
    kind: str,
    dsn_env: str,
    vectors: dict[str, Any],
    shared: bool,
    store: dict,
) -> PheasantConfig:
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "benchmark",
                "defaults": "standalone",
                "state_path": str(root / "state"),
                "workspace_root": str(root),
                "exports_path": str(root / "exports"),
            },
            "storage": {"dsn_env": dsn_env},
            "observability": {"interactions": {"enabled": False}},
            "security": {"acl_enforced": shared},
            "search": {
                "max_results_default": 50,
                "embeddings": {
                    "enabled": True,
                    "api_key_env": KEY,
                    "batch_size": 128,
                    "timeout_seconds": 300,
                    **vectors,
                },
                "vector_store": store,
            },
            "sync": {
                "limits": {"max_files": None, "max_total_mb": None},
                "source_processing": {
                    "chunk_max_chars": 2000,
                    "chunk_strategy": "auto",
                    "taxonomy_enabled": True,
                },
            },
            "sources": [
                {
                    "name": SOURCE,
                    "type": SHARED if shared else kind,
                    "path": str(docs),
                    "include": ["**/*"],
                    "sync": {"on_startup": False},
                }
            ],
        }
    )


@contextmanager
def throwaway(
    admin_dsn: str,
    documents: dict[str, str],
    vectors: dict[str, Any],
    *,
    kind: str = "markdown_folder",
    store: dict[str, Any] | None = None,
    readers: dict[str, list[str]] | None = None,
) -> Iterator[Region]:
    root = Path(tempfile.mkdtemp(prefix="pheasant-benchmark-"))
    docs = root / "documents"
    docs.mkdir()
    for name, text in documents.items():
        (docs / name).write_text(text, encoding="utf-8")
    os.environ.setdefault(KEY, "local")
    if readers is not None:
        SharedFolder.readers[str(docs)] = readers
        connector_registry.register_connector_class(SHARED, SharedFolder)
    try:
        with _database(admin_dsn) as dsn_env:
            config = _config(
                root, docs, kind, dsn_env, vectors, readers is not None, store or VECTOR_STORE
            )
            tools = PheasantTools(config)
            try:
                yield Region(tools, docs)
            finally:
                tools.engine.close()
    finally:
        SharedFolder.readers.pop(str(docs), None)
        shutil.rmtree(root, ignore_errors=True)
