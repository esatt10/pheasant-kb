from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.connections import resolve
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import exa_calls, workspace_scope
from pheasant.security.authorization import PermissionDenied
from pheasant.security.identity import Identity, bind_identity, reset_identity
from pheasant.services import exa_usage, kb_scope, search_providers
from pheasant.services.errors import InvalidRequest
from pheasant.web import exa
from tests.fake_exa import FakeExa
from tests.test_exa_settings import _config


@pytest.fixture
def tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[PheasantTools]:
    monkeypatch.setattr(exa, "DEFAULT_TRANSPORT", FakeExa())
    built = PheasantTools(_config(tmp_path))
    resolve.install(built.config, built.state)
    kb_scope.invalidate()
    yield built
    resolve.uninstall()
    kb_scope.invalidate()


def _seed(tools: PheasantTools) -> str:
    kb = tools.config.knowledge_base_id
    day = datetime.now(UTC).date().isoformat()
    rows = [
        ("", kb, "answer", "ok", 7000, "exa", "who makes widgets", 0),
        ("", kb, "answer", "ok", 9000, "estimate", "widget prices", 0),
        ("", kb, "gtm", "error", None, "none", "acme news", 0),
        ("", "secret-kb", "search", "ok", 4000, "exa", "private words", 1),
        ("ws-b", "kb-b", "answer", "ok", 12000, "exa", "b query", 0),
        ("ws-b", "kb-b", "gtm", "capped", None, "none", "b capped", 0),
    ]
    with workspace_scope.pool():
        for n, (ws, kb_id, feature, outcome, cost, source, subject, redacted) in enumerate(rows):
            exa_calls.record(
                tools.state,
                {
                    "created_at": f"{day}T00:00:0{n}.000Z",
                    "workspace_id": ws,
                    "kb_id": kb_id,
                    "feature": feature,
                    "endpoint": "search",
                    "outcome": outcome,
                    "cost_micros": cost,
                    "cost_source": source,
                    "subject": "" if redacted else subject,
                    "redacted": redacted,
                    "results": 3,
                },
            )
    return kb


def test_http_equals_mcp_with_the_same_refusals(tools: PheasantTools) -> None:
    _seed(tools)
    client = TestClient(create_app(tools.config, config_path=Path("pheasant.yaml")))
    assert client.get("/research/exa/calls").json() == tools.list_exa_calls()
    assert client.get("/research/exa/spend").json() == tools.get_exa_spend()
    filtered = client.get("/research/exa/calls", params={"feature": "gtm", "days": 7}).json()
    assert filtered == tools.list_exa_calls(feature="gtm", days=7)
    assert {c["feature"] for c in filtered["calls"]} == {"gtm"}
    for params in ({"days": 0}, {"feature": "videos"}):
        refused = client.get("/research/exa/calls", params=params)
        assert refused.status_code == 422
        with pytest.raises(InvalidRequest) as raised:
            tools.list_exa_calls(**params)
        assert refused.json()["detail"] == str(raised.value)
    spend_refused = client.get("/research/exa/spend", params={"days": 0})
    with pytest.raises(InvalidRequest) as raised:
        tools.get_exa_spend(days=0)
    assert spend_refused.json()["detail"] == str(raised.value)


def test_a_contributor_is_refused(tools: PheasantTools) -> None:
    token = bind_identity(Identity("writer", "personal_key", roles=("Contributor",)))
    try:
        with pytest.raises(PermissionDenied):
            tools.list_exa_calls()
        with pytest.raises(PermissionDenied):
            tools.get_exa_spend()
    finally:
        reset_identity(token)


def test_a_workspace_admin_sees_only_their_workspace(tools: PheasantTools) -> None:
    _seed(tools)
    with workspace_scope.bind("ws-b"):
        page = exa_usage.calls(tools.services)
        spent = exa_usage.spend(tools.services)
        with pytest.raises(InvalidRequest, match="operator"):
            exa_usage.calls(tools.services, workspace="other")
    assert {c["workspace"] for c in page["calls"]} == {"ws-b"}
    assert page["workspace"] == "ws-b"
    assert spent["totals"]["calls"] == 2
    assert [w["workspace"] for w in spent["by_workspace"]] == ["ws-b"]
    with workspace_scope.pool():
        everything = exa_usage.calls(tools.services)
        all_spend = exa_usage.spend(tools.services)
    assert len(everything["calls"]) == 6
    assert len(all_spend["by_workspace"]) == 2
    with workspace_scope.pool():
        only_b = exa_usage.calls(tools.services, workspace="ws-b")
    assert len(only_b["calls"]) == 2


def test_paging_returns_each_row_once(tools: PheasantTools) -> None:
    _seed(tools)
    seen, before = [], ""
    while True:
        page = tools.list_exa_calls(limit=4, before=before)
        seen.extend(c["id"] for c in page["calls"])
        if not page["next"]:
            break
        before = page["next"]
    assert len(seen) == len(set(seen)) == 6


def test_redacted_rows_show_no_query(tools: PheasantTools) -> None:
    _seed(tools)
    private = tools.list_exa_calls(knowledge_base="secret-kb")["calls"]
    assert private[0]["redacted"] is True and private[0]["query"] == ""
    assert "private words" not in str(tools.list_exa_calls())


def test_totals_equal_the_rows_and_the_cap_flag_matches_exa_status(
    tools: PheasantTools,
) -> None:
    kb = _seed(tools)
    tools.configure_web_research(kb, exa_monthly_cap_dollars=0.01)
    page = tools.list_exa_calls()["calls"]
    spent = tools.get_exa_spend()
    cost = sum(c["cost_micros"] or 0 for c in page)
    assert spent["totals"]["calls"] == len(page)
    assert spent["totals"]["cost_dollars"] == pytest.approx(cost / 1_000_000)
    assert spent["totals"]["estimated_dollars"] == pytest.approx(0.009)
    assert spent["totals"]["failed"] == 1
    assert spent["by_outcome"] == {"ok": 4, "error": 1, "capped": 1}
    assert sum(f["calls"] for f in spent["by_feature"]) == len(page)
    assert sum(d["calls"] for d in spent["by_day"]) == len(page)
    row = next(r for r in spent["by_knowledge_base"] if r["knowledge_base"] == kb)
    status = search_providers.exa_status(tools.services, kb)
    assert row["over_cap"] is status["over_cap"] is True
    assert row["cap_dollars"] == 0.01
    assert row["month_cost_dollars"] == status["spent_dollars"] == pytest.approx(0.016)
