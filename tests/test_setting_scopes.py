"""Which settings are the workspace's and which a knowledge base sets for itself.

``services/setting_scopes.py`` gives every ``region_settings`` section a
declared scope. These tests hold four things:

* a region with no pooled knowledge base reads and writes exactly the row it
  always did (the configured knowledge base's settings *are* the workspace's);
* a pooled knowledge base's override changes that knowledge base only, and
  ``None`` puts it back on the workspace's value;
* a change the scope cannot hold is refused with a reason, on HTTP as on the
  service;
* every section the region writes is declared, so none is shared by accident.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import (
    answer_reuse,
    artifact_settings,
    content_guard,
    kb_scope,
    live_sources,
    setting_scopes,
    web_research,
)
from pheasant.services import knowledge_bases as kb_service
from pheasant.services.errors import InvalidRequest

pytestmark = pytest.mark.module_database

KB = "kb-dev"
HEADER = "X-Pheasant-Knowledge-Base"


@pytest.fixture(scope="module")
def region(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    root = tmp_path_factory.mktemp("scopes")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "scopes",
                "state_path": str(root / "state"),
                "workspace_root": str(root),
                "exports_path": str(root / "exports"),
                "defaults": "standalone",
            },
            "server": {"host": "127.0.0.1"},
            "storage": {"graph_snapshots": False},
            "sources": [],
        }
    )
    tools = PheasantTools(config)
    services = tools.services
    kb_scope.invalidate()
    client = TestClient(create_app(config, config_path=root / "pheasant.yaml"))
    yield {
        "config": config,
        "services": services,
        "client": client,
        "configured": config.knowledge_base_id,
    }
    kb_scope.invalidate()


def _rows(services: Any, section: str) -> dict[str, dict[str, Any]]:
    rows = services.state.rows(
        "SELECT kb_id, data_json FROM region_settings WHERE section=?", (section,)
    )
    return {row["kb_id"]: json.loads(row["data_json"]) for row in rows}


def test_with_no_pooled_knowledge_base_a_change_writes_the_workspace_row(
    region: dict[str, Any],
) -> None:
    services, configured = region["services"], region["configured"]
    described = web_research.update(services, {"mode": "fallback"}, "test")
    assert described["settings"]["mode"] == "fallback"
    assert described["scope"] == "knowledge_base"
    assert described["overrides"] == []
    assert described["knowledge_base"] == configured
    assert _rows(services, "web_research") == {configured: {"mode": "fallback"}}


def test_a_pooled_knowledge_base_overrides_only_itself(region: dict[str, Any]) -> None:
    services, configured = region["services"], region["configured"]
    kb_service.create(services, kb_service.CreateRequest(name=KB))
    kb_scope.invalidate()

    # Before any override, the pooled knowledge base inherits the workspace's.
    inherited = web_research.describe(services, KB)
    assert inherited["settings"]["mode"] == "fallback"
    assert inherited["overrides"] == []

    own = web_research.update(services, {"mode": "always", "max_pages": 2}, "test", KB)
    assert own["settings"]["mode"] == "always"
    assert own["settings"]["max_pages"] == 2
    assert own["overrides"] == ["max_pages", "mode"]
    assert web_research.current(services).mode == "fallback"
    assert web_research.current(services, KB).mode == "always"

    rows = _rows(services, "web_research")
    assert rows[configured] == {"mode": "fallback"}
    assert rows[KB] == {"mode": "always", "max_pages": 2}


def test_none_puts_a_key_back_on_the_workspace_value(region: dict[str, Any]) -> None:
    services = region["services"]
    back = web_research.update(services, {"mode": None}, "test", KB)
    assert back["settings"]["mode"] == "fallback"
    assert back["overrides"] == ["max_pages"]
    cleared = web_research.update(services, {"max_pages": None}, "test", KB)
    assert cleared["overrides"] == []
    # An override with nothing left in it is no row at all.
    assert KB not in _rows(services, "web_research")


def test_a_value_equal_to_the_workspace_is_not_kept_as_an_override(
    region: dict[str, Any],
) -> None:
    services = region["services"]
    same = web_research.update(services, {"mode": "fallback"}, "test", KB)
    assert same["overrides"] == []
    assert KB not in _rows(services, "web_research")


def test_scope_workspace_from_a_pooled_knowledge_base_changes_every_one(
    region: dict[str, Any],
) -> None:
    services, configured = region["services"], region["configured"]
    web_research.update(services, {"mode": "off", "scope": "workspace"}, "test", KB)
    assert web_research.current(services).mode == "off"
    assert web_research.current(services, KB).mode == "off"
    assert _rows(services, "web_research")[configured] == {}
    web_research.update(services, {"mode": "fallback"}, "test")


def test_the_refusals_say_what_is_shared(region: dict[str, Any]) -> None:
    services = region["services"]
    with pytest.raises(InvalidRequest, match="workspace defaults"):
        web_research.update(services, {"mode": "always", "scope": "knowledge_base"}, "test")
    # The index cadence drives shared machinery, so it stays one value.
    with pytest.raises(InvalidRequest, match="send them with scope 'workspace'"):
        artifact_settings.update(services, {"index_interval_seconds": 60}, "test", KB)
    with pytest.raises(InvalidRequest, match="a knowledge base may override"):
        artifact_settings.update(
            services, {"index_interval_seconds": 60, "scope": "knowledge_base"}, "test", KB
        )
    with pytest.raises(InvalidRequest, match="scope must be one of"):
        web_research.update(services, {"mode": "off", "scope": "galaxy"}, "test", KB)


def test_the_other_per_knowledge_base_settings_follow_the_same_rule(
    region: dict[str, Any],
) -> None:
    services = region["services"]
    reuse = answer_reuse.update(services, {"mode": "auto"}, "test", KB)
    assert reuse["overrides"] == ["mode"]
    assert answer_reuse.current(services).mode == "off"
    assert answer_reuse.current(services, KB).mode == "auto"

    saving = artifact_settings.update(services, {"auto_save": True}, "test", KB)
    assert saving["overrides"] == ["auto_save"]
    assert artifact_settings.current(services, KB).auto_save is True
    assert artifact_settings.current(services).auto_save is False

    live = live_sources.update_settings(services, {"enabled": False}, "test", KB)
    assert live["overrides"] == ["enabled"]
    assert live_sources.settings(services, KB).enabled is False
    assert live_sources.settings(services).enabled is True

    guarded = content_guard.update_policy(
        services, {"enabled": True, "actions": {"contact": "mask"}}, "test", KB
    )
    assert set(guarded["overrides"]) == {"enabled", "actions"}
    assert content_guard.policy_for(services, KB).enabled is True
    assert content_guard.policy_for(services, KB).action("contact") == "mask"
    assert content_guard.policy_for(services).enabled is False
    assert content_guard.policy_for(services).action("contact") == "allow"
    # The exception is the workspace's: a knowledge base does not set it alone.
    with pytest.raises(InvalidRequest):
        content_guard.update_policy(services, {"business_contact_exception": False}, "test", KB)


def test_http_reads_the_knowledge_base_the_request_is_bound_to(region: dict[str, Any]) -> None:
    client = region["client"]
    web_research.update(region["services"], {"mode": "always"}, "test", KB)
    bound = client.get("/research/settings", headers={HEADER: KB}).json()
    assert bound["settings"]["mode"] == "always"
    assert bound["knowledge_base"] == KB
    plain = client.get("/research/settings").json()
    assert plain["settings"]["mode"] == "fallback"

    refused = client.put(
        "/artifacts/settings",
        json={"index_interval_seconds": 60, "scope": "knowledge_base"},
        headers={HEADER: KB},
    )
    assert refused.status_code == 422
    assert "a knowledge base may override" in refused.text

    catalog = client.get("/settings/scopes", headers={HEADER: KB}).json()
    assert catalog["knowledge_base"] == KB
    by_name = {row["section"]: row for row in catalog["sections"]}
    assert by_name["web_research"]["overrides"] == ["mode"]
    assert by_name["region_controls"]["scope"] == "workspace"
    assert by_name["session_policy"]["scope"] == "workspace"


def test_workspace_sections_refuse_a_knowledge_base_scope(region: dict[str, Any]) -> None:
    services = region["services"]
    with pytest.raises(InvalidRequest, match="workspace-wide"):
        setting_scopes.target(
            services, "region_controls", ("suspended",), {}, KB, "knowledge_base", {}
        )


def test_every_section_the_region_writes_is_declared() -> None:
    """A section nobody declared is one nobody can tell is shared."""

    root = Path(__file__).resolve().parents[1] / "src" / "pheasant"
    constant = re.compile(r"^(?:\w*SECTION\w*|REGION_CONTROLS)\s*=\s*\"(\w+)\"", re.M)
    literal = re.compile(r"region_settings[^\n]*section\s*=\s*'(\w+)'")
    found: set[str] = set()
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "region_settings" not in text:
            continue
        found.update(constant.findall(text))
        found.update(literal.findall(text))
    found.discard("section_has_chunk")
    assert found, "the scan found no sections; its patterns are stale"
    missing = sorted(found - set(setting_scopes.SECTIONS))
    assert not missing, f"undeclared region_settings sections: {missing}"
