from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pheasant.config.schema import PheasantConfig
from pheasant.connections import resolve, vault
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import exa_calls, workspace_scope
from pheasant.services import kb_scope, search_providers, web_research
from pheasant.services import knowledge_bases as kb_service
from pheasant.services.workspaces import workspace_of_kb
from pheasant.telemetry import spend
from pheasant.web import exa, reader, search
from pheasant.web.reader import Page
from pheasant.web.search import ProviderChain, SearchHit, SearchUnavailable
from tests.fake_exa import FakeExa

KEY = "exa-chain-key-0123456789"
POOLED = "exa-chain-pooled"


class FakeSearx:
    name = "searxng"

    def __init__(self) -> None:
        self._timeout = 10.0
        self.queries: list[str] = []

    def search(self, query: str, count: int = 6, *, time_range: str | None = None):
        self.queries.append(query)
        return [SearchHit(url="https://searx.example.com/page", title="searx")]


class FakeReader:
    def read(self, url: str) -> Page:
        return Page(
            url=url, title="t", text="Pheasants roost in trees.", read_at=0.0, requested=url
        )


def _config(root: Path) -> PheasantConfig:
    return PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "exa-chain",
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
def searx(monkeypatch: pytest.MonkeyPatch) -> FakeSearx:
    provider = FakeSearx()
    monkeypatch.setattr(search, "provider_for", lambda *_a, **_k: provider)
    return provider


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
        state.execute(
            "UPDATE connections SET workspace_id=? WHERE name=? AND workspace_id<>?",
            (workspace, name, workspace),
        )


def _home(tools: PheasantTools) -> tuple[str, str]:
    kb = tools.config.knowledge_base_id
    workspace = workspace_of_kb(tools.services, kb)
    _put(tools.state, "exa", workspace, KEY)
    return kb, workspace


def _rows(tools: PheasantTools) -> list[dict[str, Any]]:
    with workspace_scope.pool():
        return [dict(r) for r in tools.state.rows("SELECT * FROM exa_calls ORDER BY created_at")]


def test_a_kb_listing_exa_first_answers_through_exa_and_logs_the_query(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx
) -> None:
    kb, workspace = _home(tools)
    tools.configure_web_research(kb, providers=["exa", "searxng"])
    chain = search_providers.provider_chain(tools.services, kb, "answer")
    assert isinstance(chain, ProviderChain) and chain.name == "exa+searxng"
    hits = chain.search("pheasant roosting habits", 5)
    assert hits and all(h.provider == "exa" for h in hits)
    assert chain.last_provider == "exa" and chain.last_cost_micros == 7000
    assert not searx.queries
    assert fake.requests[0]["headers"]["x-api-key"] == KEY
    assert fake.requests[0]["body"]["contents"]
    row = _rows(tools)[-1]
    assert row["feature"] == "answer" and row["kb_id"] == kb and row["outcome"] == "ok"
    assert row["subject"] == "pheasant roosting habits" and row["results"] == len(hits)
    assert row["cost_micros"] == 7000 and row["redacted"] == 0
    from pheasant.telemetry.usage import workspace_token

    assert row["workspace_id"] == workspace_token(workspace)


def test_exa_at_402_falls_back_to_searxng_and_the_block_says_why(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb, _ = _home(tools)
    tools.configure_web_research(kb, providers=["exa", "searxng"], mode="always")
    fake.fail("search", 402, times=10)
    monkeypatch.setattr(
        reader.PageReader, "from_settings", classmethod(lambda cls, *a, **k: FakeReader())
    )
    monkeypatch.setattr(web_research, "_model", lambda *_a: None)
    monkeypatch.setattr(web_research, "keep_pages", lambda *_a, **_k: {"source_name": None})
    request = SimpleNamespace(
        question="Where do pheasants roost at night?", web=None, options={}, knowledge_base=kb
    )
    payload: dict[str, Any] = {"question": request.question, "citations": [], "steps": []}
    web_research.augment(tools.services, request, payload, tools.config)
    block = payload["web"]
    assert block["provider"] == "searxng"
    assert block["fallbacks"][0]["provider"] == "exa"
    assert "402" in block["fallbacks"][0]["reason"]
    assert searx.queries
    assert {r["outcome"] for r in _rows(tools)} == {"out_of_budget"}


def test_at_the_kb_cap_exa_is_not_called_and_searxng_answers(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx
) -> None:
    kb, _ = _home(tools)
    tools.configure_web_research(kb, providers=["exa", "searxng"], exa_monthly_cap_dollars=0.001)
    chain = search_providers.provider_chain(tools.services, kb, "answer")
    hits = chain.search("pheasant diet in winter")
    assert hits[0].provider == "" and chain.last_provider == "searxng"
    assert fake.requests == []
    row = _rows(tools)[-1]
    assert row["outcome"] == "capped" and "cap of $0.001" in row["error"]
    assert row["subject"] == "pheasant diet in winter"
    assert chain.fallbacks[0]["provider"] == "exa"


def test_refuse_at_the_cap_stops_the_search_with_the_cap_message(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx
) -> None:
    kb, _ = _home(tools)
    tools.configure_web_research(
        kb, providers=["exa", "searxng"], exa_monthly_cap_dollars=0, exa_over_cap="refuse"
    )
    chain = search_providers.provider_chain(tools.services, kb, "answer")
    with pytest.raises(exa.ExaCapped, match="Exa cap of \\$0 a month is reached"):
        chain.search("pheasant diet in winter")
    assert fake.requests == [] and searx.queries == []


def test_the_workspace_cap_counts_every_kb(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx
) -> None:
    kb, workspace = _home(tools)
    from pheasant.telemetry.usage import workspace_token

    with workspace_scope.pool():
        exa_calls.record(
            tools.state,
            {
                "workspace_id": workspace_token(workspace),
                "kb_id": "another-kb",
                "feature": "answer",
                "endpoint": "search",
                "cost_micros": 50_000,
                "cost_source": "exa",
                "outcome": "ok",
            },
        )
    tools.configure_web_research(kb, providers=["exa"])
    tools.configure_web_search(exa_workspace_monthly_cap_dollars=0.05)
    chain = search_providers.provider_chain(tools.services, kb, "answer")
    with pytest.raises(SearchUnavailable, match="workspace's Exa cap"):
        chain.search("pheasant habitats")
    assert fake.requests == []


@pytest.mark.parametrize("switch", ["suspended", "over"])
def test_the_region_kill_switch_and_spend_limit_stop_exa(
    tools: PheasantTools,
    fake: FakeExa,
    searx: FakeSearx,
    monkeypatch: pytest.MonkeyPatch,
    switch: str,
) -> None:
    kb, _ = _home(tools)
    tools.configure_web_research(kb, providers=["exa", "searxng"])
    if switch == "suspended":
        monkeypatch.setattr(spend.GUARD, "suspended", lambda: {"suspended": True})
        reason = "the region is suspended"
    else:
        monkeypatch.setattr(spend.GUARD, "over", lambda: spend.SpendLimitReached(5.0, 5.0))
        reason = "monthly spend limit is reached"
    chain = search_providers.provider_chain(tools.services, kb, "answer")
    chain.search("pheasant roosting")
    assert fake.requests == [] and chain.last_provider == "searxng"
    assert reason in _rows(tools)[-1]["error"]


def test_a_pooled_kb_in_another_workspace_uses_that_workspace_key(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx
) -> None:
    _home(tools)
    services = tools.services
    kb_service.create(services, kb_service.CreateRequest(name=POOLED))
    with workspace_scope.pool():
        tools.state.execute(
            "UPDATE knowledge_base_lifecycle SET workspace_id='ws-b' WHERE kb_id=?", (POOLED,)
        )
    kb_scope.invalidate()
    assert workspace_of_kb(services, POOLED) == "ws-b"
    tools.configure_web_research(POOLED, providers=["exa"])
    assert search_providers.provider_chain(services, POOLED, "gtm") is None
    _put(tools.state, "exa", "ws-b", "key-b")
    assert workspace_scope.bound() is None
    chain = search_providers.provider_chain(services, POOLED, "gtm")
    chain.search("robotics startups in Ohio")
    assert fake.requests[-1]["headers"]["x-api-key"] == "key-b"
    assert "contents" not in fake.requests[-1]["body"]
    row = _rows(tools)[-1]
    assert row["workspace_id"] == "ws-b" and row["feature"] == "gtm"


def test_a_private_kb_logs_no_query(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb, _ = _home(tools)
    tools.configure_web_research(kb, providers=["exa"])
    monkeypatch.setattr(search_providers, "_private", lambda *_a: True)
    chain = search_providers.provider_chain(tools.services, kb, "answer")
    chain.search("a private question about pheasants")
    row = _rows(tools)[-1]
    assert row["redacted"] == 1 and row["subject"] == ""
    assert fake.requests[-1]["body"]["query"] == "a private question about pheasants"


def test_private_reads_the_lifecycle_visibility(tools: PheasantTools) -> None:
    kb_service.create(tools.services, kb_service.CreateRequest(name=POOLED))
    kb_scope.invalidate()
    assert search_providers._private(tools.services, POOLED) is False
    with workspace_scope.pool():
        tools.state.execute(
            "UPDATE knowledge_base_lifecycle SET visibility='private' WHERE kb_id=?", (POOLED,)
        )
    kb_scope.invalidate()
    assert search_providers._private(tools.services, POOLED) is True


def test_with_no_exa_the_provider_is_the_bare_searxng_object(
    tools: PheasantTools, fake: FakeExa, searx: FakeSearx
) -> None:
    kb, _ = _home(tools)
    assert search_providers.provider_chain(tools.services, kb, "answer") is searx
    tools.configure_web_research(kb, providers=["searxng", "exa"])
    tools.configure_web_search(exa_features=["gtm"])
    assert search_providers.provider_chain(tools.services, kb, "answer") is searx
    assert fake.requests == []


def test_standalone_default_never_calls_exa(tools: PheasantTools, fake: FakeExa) -> None:
    kb = tools.config.knowledge_base_id
    assert search_providers.provider_chain(tools.services, kb, "answer") is None
    assert web_research.connected(tools.services) is False
    assert fake.requests == [] and _rows(tools) == []
