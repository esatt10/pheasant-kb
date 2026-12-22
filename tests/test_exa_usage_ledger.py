from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pheasant.persistence import exa_calls
from pheasant.persistence.state_store import StateStore
from pheasant.security.identity import Identity, bind_identity, reset_identity
from pheasant.services import ServiceContext, region_controls, usage
from pheasant.telemetry import spend
from pheasant.telemetry import usage as metering
from pheasant.telemetry.usage import METER
from pheasant.web import exa_ledger
from pheasant.web.exa import ExaCall
from tests.test_usage_metering import _config


def _call(cost: int | None = 7000, outcome: str = "ok") -> ExaCall:
    return ExaCall(
        endpoint="search",
        subject="robotics startups",
        search_type="auto",
        resolved_type="auto",
        category="",
        requested=6,
        results=3,
        cost_micros=cost,
        cost_source="exa" if cost is not None else "none",
        latency_ms=120,
        outcome=outcome,
        error="",
        request_id="req-1",
    )


@pytest.fixture
def region(tmp_path: Path):
    config = _config(tmp_path)
    state = StateStore()
    state.migrate()
    spend.GUARD.bind(config, state)
    METER.bind(state, config.knowledge_base_id)
    token = bind_identity(Identity("shared-token", "api_token", roles=("Admin",)))
    yield ServiceContext(config, state, None)
    reset_identity(token)
    METER.unbind(state)
    spend.GUARD.unbind(state)
    state.close()


def _record(context: Any, call: ExaCall, **kwargs: Any) -> None:
    exa_ledger.recorder(
        context.state,
        workspace="",
        kb_id=context.config.knowledge_base_id,
        feature="answer",
        connection="exa",
        **kwargs,
    )(call)


def test_a_recorded_call_lands_in_the_usage_ledger_as_web_search(region):
    _record(region, _call())
    METER.flush()
    rows = region.state.rows(
        "SELECT kind, model, requests, cost_micros FROM usage_daily WHERE kind=?",
        (metering.WEB_SEARCH,),
    )
    assert [dict(r) for r in rows] == [
        {"kind": "web_search", "model": "exa:auto", "requests": 1, "cost_micros": 7000}
    ]
    logged = exa_calls.page(
        region.state,
        workspace=None,
        kb_id=None,
        feature=None,
        since_day="2000-01-01",
        limit=10,
        before=None,
    )
    assert logged[0]["subject"] == "robotics startups" and logged[0]["cost_micros"] == 7000


def test_a_private_knowledge_base_logs_no_query_text(region):
    _record(region, _call(), redacted=True)
    logged = exa_calls.page(
        region.state,
        workspace=None,
        kb_id=None,
        feature=None,
        since_day="2000-01-01",
        limit=10,
        before=None,
    )
    assert logged[0]["subject"] == "" and logged[0]["redacted"] == 1


def test_usage_totals_show_web_searches_and_their_cost_to_an_operator(region):
    _record(region, _call())
    _record(region, _call(cost=None, outcome="error"))
    body = usage.describe(region, days=7)
    totals = body["totals"]
    assert totals["web_searches"] == 2
    assert totals["web_search_cost"] == 0.007 and totals["cost"] == 0.007
    assert totals["model_calls"] == 0


def test_the_month_spend_counts_exa_held_and_flushed(region):
    _record(region, _call())
    assert spend.month_spend(region.config, region.state)["spent"] == pytest.approx(0.007)
    METER.flush()
    assert spend.month_spend(region.config, region.state)["spent"] == pytest.approx(0.007)


def test_exa_spend_alone_trips_the_region_spend_limit(region):
    region_controls.update(region, {"monthly_spend_limit": 0.01})
    spend.GUARD.forget()
    _record(region, _call())
    assert spend.GUARD.over() is None
    _record(region, _call())
    refusal = spend.GUARD.over()
    assert refusal is not None and refusal.spent == pytest.approx(0.014)


def test_a_failing_state_write_does_not_raise(region, monkeypatch):
    def broken(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("database is down")

    monkeypatch.setattr(exa_calls, "record", broken)
    monkeypatch.setattr(exa_calls, "prune", broken)
    exa_ledger._PRUNED.clear()
    _record(region, _call())
    assert any(r["model"] == "exa:auto" for r in METER.pending_model_rows("2000-01-01"))
