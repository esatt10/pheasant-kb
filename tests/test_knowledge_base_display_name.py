"""The configured knowledge base can carry a label other than its id.

``pheasant.name`` is the configured knowledge base's id, and every stored row
is keyed by it, so renaming it orphans the index. ``pheasant.display_name``
changes only what people see, and its slug names the same knowledge base
wherever one is named: the header, ``/k/<slug>/`` and an MCP argument. A
pooled knowledge base may not take that slug. With no ``display_name`` the
label is the id, as before.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import kb_scope
from pheasant.services.errors import ConfiguredKnowledgeBase

pytestmark = pytest.mark.module_database

HEADER = "X-Pheasant-Knowledge-Base"
ID = "pheasant-kb"
LABEL = "KB Personal"
ALIAS = "kb-personal"


def _config(root: Path, display_name: str | None) -> PheasantConfig:
    workspace = root / "workspace"
    (workspace / "docs").mkdir(parents=True, exist_ok=True)
    (workspace / "docs" / "notes.md").write_text(
        "# Notes\n\nThe heron migrates north in spring.\n", encoding="utf-8"
    )
    pheasant: dict[str, Any] = {
        "name": ID,
        "state_path": str(root / "state"),
        "workspace_root": str(workspace),
        "exports_path": str(root / "exports"),
        "defaults": "standalone",
    }
    if display_name is not None:
        pheasant["display_name"] = display_name
    return PheasantConfig.model_validate(
        {
            "pheasant": pheasant,
            "server": {"host": "127.0.0.1"},
            "storage": {"graph_snapshots": False},
            "sources": [
                {
                    "name": "docs",
                    "type": "markdown_folder",
                    "path": str(workspace / "docs"),
                    "include": ["**/*.md"],
                }
            ],
        }
    )


def test_without_a_display_name_the_label_is_the_id() -> None:
    config = PheasantConfig.model_validate({"pheasant": {"name": ID, "defaults": "standalone"}})
    assert config.knowledge_base_name == ID
    assert config.knowledge_base_alias is None


def test_a_display_name_that_slugs_to_the_id_adds_no_alias() -> None:
    config = PheasantConfig.model_validate(
        {"pheasant": {"name": ID, "display_name": "Pheasant KB", "defaults": "standalone"}}
    )
    assert config.knowledge_base_name == "Pheasant KB"
    assert config.knowledge_base_alias is None


@pytest.fixture(scope="module")
def region(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    root = tmp_path_factory.mktemp("display-name")
    config = _config(root, LABEL)
    assert config.knowledge_base_id == ID
    assert config.knowledge_base_alias == ALIAS
    tools = PheasantTools(config)
    tools.engine.sync_source("docs", "full")
    tools.engine.reload_graph()
    kb_scope.invalidate()
    client = TestClient(create_app(config, config_path=root / "pheasant.yaml"))
    yield {"config": config, "tools": tools, "client": client}
    kb_scope.invalidate()


def test_the_listing_shows_the_label_and_keeps_the_id(region: dict[str, Any]) -> None:
    listed = region["client"].get("/knowledge-bases").json()
    first = listed["knowledge_bases"][0]
    assert first["id"] == ID
    assert first["name"] == LABEL
    assert listed["configured"] == ID
    described = region["client"].get("/knowledge-base").json()
    assert described["id"] == ID
    assert described["display_name"] == LABEL


def test_the_alias_names_the_configured_knowledge_base_on_every_surface(
    region: dict[str, Any],
) -> None:
    client, tools = region["client"], region["tools"]
    plain = client.post("/search", json={"query": "heron"})
    assert plain.status_code == 200, plain.text
    expected = [hit.get("node_id") for hit in plain.json()["results"]]
    assert expected

    by_header = client.post("/search", json={"query": "heron"}, headers={HEADER: ALIAS})
    assert by_header.status_code == 200, by_header.text
    assert [hit.get("node_id") for hit in by_header.json()["results"]] == expected

    by_prefix = client.post(f"/k/{ALIAS}/search", json={"query": "heron"})
    assert by_prefix.status_code == 200, by_prefix.text
    assert [hit.get("node_id") for hit in by_prefix.json()["results"]] == expected

    over_mcp = tools.search_context(ALIAS, "heron")
    assert [hit.get("node_id") for hit in over_mcp["results"]] == expected

    sources = tools.list_sources(ALIAS)
    assert [entry["name"] for entry in sources["sources"]] == ["docs"]


def test_a_pooled_knowledge_base_cannot_take_the_alias(region: dict[str, Any]) -> None:
    response = region["client"].post("/knowledge-bases", json={"name": ALIAS})
    assert response.status_code == 409
    assert response.json()["code"] == "KNOWLEDGE_BASE_EXISTS"


def test_the_alias_has_no_lifecycle(region: dict[str, Any]) -> None:
    with pytest.raises(ConfiguredKnowledgeBase):
        region["tools"].manage_knowledge_base(ALIAS, "archive")
