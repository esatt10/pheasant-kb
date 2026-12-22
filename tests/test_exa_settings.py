from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.connections import resolve, vault
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import workspace_scope
from pheasant.security.authorization import PermissionDenied
from pheasant.security.identity import Identity, bind_identity, reset_identity
from pheasant.services import kb_scope, search_providers, web_research
from pheasant.services import knowledge_bases as kb_service
from pheasant.services.errors import InvalidRequest
from pheasant.web import exa
from tests.fake_exa import FakeExa

KB = "exa-settings-pooled"
KEY = "exa-test-key-0123456789"


def _config(root: Path) -> PheasantConfig:
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "exa-settings",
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


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeExa:
    transport = FakeExa()
    monkeypatch.setattr(exa, "DEFAULT_TRANSPORT", transport)
    monkeypatch.delenv("PHEASANT_CREDENTIAL_KEY", raising=False)
    return transport


@pytest.fixture
def tools(tmp_path: Path, fake: FakeExa) -> Iterator[PheasantTools]:
    built = PheasantTools(_config(tmp_path))
    resolve.install(built.config, built.state)
    kb_scope.invalidate()
    yield built
    resolve.uninstall()
    kb_scope.invalidate()


def _put(state: Any, name: str, workspace: str, secret: str) -> None:
    with workspace_scope.pool():
        vault.put(
            state,
            key=resolve.key(create=True),
            name=name,
            provider="exa",
            method="token",
            secret={"api_key": secret},
            details={},
            now=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        )
        state.execute("UPDATE connections SET workspace_id=? WHERE name=?", (workspace, name))


def test_connecting_exa_seals_the_key_checks_websets_and_logs_the_check(
    tools: PheasantTools, fake: FakeExa
) -> None:
    result = tools.connect_service("exa", {"api_key": KEY})
    assert result["status"] == "connected"
    assert result["connection"]["check"]["ok"] is True
    assert "Websets available" in result["connection"]["check"]["detail"]
    assert KEY not in json.dumps(result)
    assert KEY not in json.dumps(tools.list_connections())
    stored = dict(tools.state.rows("SELECT * FROM connections WHERE name='exa'")[0])
    assert KEY not in json.dumps(stored)
    assert fake.requests[0]["route"] == "websets.list"
    assert fake.requests[0]["headers"]["x-api-key"] == KEY
    with workspace_scope.pool():
        rows = tools.state.rows("SELECT feature, endpoint, outcome, kb_id FROM exa_calls")
    assert [dict(r) for r in rows] == [
        {"feature": "connection_check", "endpoint": "websets.list", "outcome": "ok", "kb_id": ""}
    ]


def test_a_plan_without_websets_is_accepted_for_search_only(
    tools: PheasantTools, fake: FakeExa
) -> None:
    fake.fail("websets.list", 404)
    result = tools.connect_service("exa", {"api_key": KEY})
    assert "search only" in result["connection"]["check"]["detail"]
    assert [r["route"] for r in fake.requests] == ["websets.list", "search"]


def test_a_rejected_key_is_not_stored(tools: PheasantTools, fake: FakeExa) -> None:
    from pheasant.services.errors import ConnectionRejected

    fake.fail("websets.list", 401)
    with pytest.raises(ConnectionRejected, match="Exa rejected it"):
        tools.connect_service("exa", {"api_key": KEY})
    assert tools.state.rows("SELECT name FROM connections") == []


def test_exact_secret_reads_only_the_named_workspace_even_in_the_pool(
    tools: PheasantTools,
) -> None:
    _put(tools.state, "exa", "ws-a", "key-a")
    assert resolve.exact_secret("exa", "ws-a") == "key-a"
    assert resolve.exact_secret("exa", "ws-b") is None
    with workspace_scope.pool():
        assert resolve.exact_secret("exa", "ws-a") == "key-a"
        assert resolve.exact_secret("exa", "ws-b") is None
    with workspace_scope.bind("ws-b"):
        assert resolve.exact_secret("exa", "ws-b") is None
    assert resolve.exact_secret("exa", "ws-a", providers_allowed=("openai",)) is None


def test_kb_keys_round_trip_on_both_surfaces_with_the_same_refusals(
    tools: PheasantTools,
) -> None:
    client = TestClient(create_app(tools.config, config_path=Path("pheasant.yaml")))
    body = {
        "providers": ["searxng", "exa"],
        "exa_type": "deep-lite",
        "exa_passages": False,
        "exa_monthly_cap_dollars": 5,
        "exa_over_cap": "refuse",
    }
    http = client.put("/research/settings", json=body)
    assert http.status_code == 200, http.text
    settings = http.json()["settings"]
    assert settings["providers"] == ["searxng", "exa"]
    assert settings["exa_type"] == "deep-lite"
    assert settings["exa_passages"] is False
    assert settings["exa_monthly_cap_dollars"] == 5.0
    assert settings["exa_over_cap"] == "refuse"
    assert http.json()["providers"] == ["searxng", "exa"]
    assert http.json()["exa"]["connected"] is False
    assert isinstance(http.json()["searxng_connected"], bool)

    mcp = tools.configure_web_research(
        tools.config.knowledge_base_id,
        providers=["exa"],
        exa_type="lite",
        exa_monthly_cap_dollars=0.5,
    )
    assert mcp["settings"]["providers"] == ["exa"]
    assert web_research.current(tools.services).exa_type == "lite"
    assert web_research.current(tools.services).exa_over_cap == "refuse"

    for bad, fragment in (({"providers": ["brave"]}, "brave"), ({"exa_type": "turbo"}, "exa_type")):
        refused = client.put("/research/settings", json=bad)
        assert refused.status_code == 422
        with pytest.raises(InvalidRequest) as raised:
            tools.configure_web_research(tools.config.knowledge_base_id, **bad)
        assert refused.json()["detail"] == str(raised.value)
        assert fragment in str(raised.value)


def test_workspace_defaults_reach_a_pooled_kb_which_may_override_them(
    tools: PheasantTools,
) -> None:
    services = tools.services
    kb_service.create(services, kb_service.CreateRequest(name=KB))
    kb_scope.invalidate()
    tools.configure_web_research(KB, providers=["searxng", "exa"], scope="workspace")
    assert web_research.current(services, KB).providers == ["searxng", "exa"]
    tools.configure_web_research(KB, providers=["exa"], exa_monthly_cap_dollars=2)
    assert web_research.current(services, KB).providers == ["exa"]
    assert web_research.current(services, KB).exa_monthly_cap_dollars == 2.0
    assert web_research.current(services).providers == ["searxng", "exa"]
    assert search_providers.workspace_settings(services, KB).providers == ["exa"]


def test_workspace_settings_need_security_manage_on_both_surfaces(
    tools: PheasantTools,
) -> None:
    client = TestClient(create_app(tools.config, config_path=Path("pheasant.yaml")))
    http = client.put(
        "/research/workspace",
        json={"exa_connection": "exa-team", "exa_features": "answers, GTM"},
    )
    assert http.status_code == 200, http.text
    mcp = tools.configure_web_search()
    assert http.json() == mcp
    assert mcp["settings"]["exa_connection"] == "exa-team"
    assert mcp["settings"]["exa_features"] == ["answers", "gtm"]
    assert mcp["connection"] == {
        "name": "exa-team",
        "connected": False,
        "checked": None,
        "detail": "not connected",
    }
    capped = tools.configure_web_search(exa_workspace_monthly_cap_dollars=10)
    assert capped["settings"]["exa_workspace_monthly_cap_dollars"] == 10.0
    reset = tools.configure_web_search(reset=["exa_connection"])
    assert reset["settings"]["exa_connection"] == "exa"
    assert reset == client.get("/research/workspace").json()

    with pytest.raises(InvalidRequest) as raised:
        tools.configure_web_search(exa_features=["videos"])
    refused = client.put("/research/workspace", json={"exa_features": ["videos"]})
    assert refused.json()["detail"] == str(raised.value)
    unknown = client.put("/research/workspace", json={"mode": "always"})
    assert "known: exa_connection" in unknown.json()["detail"]

    token = bind_identity(Identity("writer", "personal_key", roles=("Contributor",)))
    try:
        with pytest.raises(PermissionDenied):
            tools.configure_web_search(exa_connection="x")
        with pytest.raises(PermissionDenied):
            search_providers.describe(tools.services)
    finally:
        reset_identity(token)


def test_a_contributor_is_refused_over_http(tmp_path: Path, monkeypatch, fake: FakeExa) -> None:
    monkeypatch.setenv("PHEASANT_API_TOKEN", "admin-test-token")
    monkeypatch.setenv("CONTRIBUTOR_TEST_TOKEN", "contributor-test-token")
    config = _config(tmp_path)
    config.security.api_auth.role_tokens = {"CONTRIBUTOR_TEST_TOKEN": "Contributor"}
    app = create_app(config, config_path=str(tmp_path / "pheasant.yaml"))
    with TestClient(app) as client:
        writer = {"Authorization": "Bearer contributor-test-token"}
        admin = {"Authorization": "Bearer admin-test-token"}
        refused = client.put("/research/workspace", headers=writer, json={"exa_connection": "x"})
        assert refused.status_code == 403
        assert client.get("/research/workspace", headers=writer).status_code == 403
        assert client.get("/research/workspace", headers=admin).status_code == 200
    app.state.engine.close()


def test_an_exa_connection_in_the_workspace_shows_as_connected(tools: PheasantTools) -> None:
    tools.connect_service("exa", {"api_key": KEY})
    status = search_providers.exa_status(tools.services, None)
    assert status["connected"] is True
    assert status["connection"] == "exa"
    assert status["spent_dollars"] == 0
    assert status["over_cap"] is False
    described = tools.configure_web_search()
    assert described["connection"]["connected"] is True
    assert "Websets" in described["connection"]["detail"]


def test_with_nothing_changed_the_standalone_path_is_unchanged(tools: PheasantTools) -> None:
    from pheasant.config.assistant_web import AssistantWebSettings

    settings = web_research.current(tools.services)
    assert settings == AssistantWebSettings()
    assert settings.provider_order() == ["searxng"]
    assert web_research.connected(tools.services) is False
    described = web_research.describe(tools.services)
    assert described["providers"] == ["searxng"]
    assert described["exa"]["reason"] == "EXA_NOT_CONNECTED"
