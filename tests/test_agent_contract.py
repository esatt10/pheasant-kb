# ruff: noqa: F811
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.config.schema import PheasantConfig
from pheasant.persistence import change_events, run_store, workspace_scope
from pheasant.security.authorization import background_target
from pheasant.services import agent_settings
from tests.test_agent_approvals import _sync, notes  # noqa: F401
from tests.test_agent_runs_api import _start
from tests.test_agent_sessions import (  # noqa: F401
    LOOK,
    _adds,
    _call,
    _card,
    _found,
    _press,
    _say,
    region,
    shared,
)
from tests.test_living_wiki import _built, _page, _write, desk  # noqa: F401

pytestmark = pytest.mark.module_database
ROOT = Path(__file__).resolve().parents[1]
ANN = "ann@example.com"
TEMP = {"scope": "knowledge_base", "knowledge_base": "temp"}


def _does(region: dict[str, Any], name: str, words: str, **fields: Any) -> dict[str, Any]:
    plan = {"kind": "do", "steps": [{"do": name, "kb": "temp", **fields}]}
    return _press(region, _card(_say(region, words, plan)))


def test_id_4_an_audit_entry_names_the_person_the_agent_the_run_and_the_approval(region):
    told = _start(region, LOOK, _adds(*region["search"].urls))
    yes = {"approve": True}
    done = _call(region, "POST", f"/approvals/{told['approval']}", "dana", yes)
    events = _call(region, "GET", "/audit?limit=100", "op")["events"]
    mine = [one for one in events if one["details"].get("agent_step") == done["step"]]
    assert mine, events[:3]
    for one in mine:
        assert one["actor"].startswith("dana")
        assert one["details"]["agent"] == "pheasant"
        assert one["details"]["agent_run"] == told["id"]
        assert one["details"]["agent_approval"] == told["approval"]
        assert one["details"]["agent_session"]


@pytest.mark.parametrize("mode", ["off", "fallback"])
def test_gtm_2_with_the_web_off_gtm_sends_no_query_however_the_agent_was_asked(region, mode):
    pytest.importorskip("pheasant_gtm")
    set_to = region["client"].put(
        "/research/settings",
        json={"mode": mode},
        headers={**region["op"], "X-Pheasant-Knowledge-Base": "temp"},
    )
    assert set_to.status_code == 200, set_to.text
    done = _does(region, "gtm.start_run", "Run research on Acme without adding it", company="Acme")
    step = _call(region, "GET", f"/agent/steps/{done['step']}", "dana")
    session = {"settings": {"web": "on"}}
    _call(region, "PUT", f"/agent/sessions/{step['session']}/settings?place=agent", "dana", session)
    region["search"].queries.clear()
    region["search"].urls = []
    _does(
        region,
        "gtm.step_run",
        "Take that research run one step on",
        run=step["run"]["id"],
    )
    assert bool(region["search"].queries) is (mode != "off")


def test_gtm_4_a_run_the_agent_started_is_the_same_in_gtm_and_in_the_session(region):
    pytest.importorskip("pheasant_gtm")
    done = _does(region, "gtm.start_run", "Run research on Acme without adding it", company="Acme")
    step = _call(region, "GET", f"/agent/steps/{done['step']}", "dana")
    here = {**region["dana"], "X-Pheasant-Knowledge-Base": "temp"}
    held = region["client"].get(f"/gtm/runs/{step['run']['id']}", headers=here).json()
    assert (step["run"]["id"], step["run"]["state"]) == (held["run_id"], held["phase"])
    assert "cost" not in step["run"], "only an operator sees GTM's cost, in either place"
    paused = region["client"].post(
        f"/gtm/runs/{held['run_id']}/control", json={"paused": True}, headers=here
    )
    assert paused.status_code == 200, paused.text
    session = _call(region, "GET", f"/agent/sessions/{step['session']}", "dana")
    [again] = [one for one in session["steps"] if one["id"] == done["step"]]
    assert again["run"]["state"] == "paused"


def test_gtm_4_an_operator_sees_the_cost_gtm_recorded(region):
    pytest.importorskip("pheasant_gtm")
    from pheasant_gtm import followed

    from pheasant.security.identity import bind_identity, reset_identity

    context = region["client"].app.state.services
    done = _does(region, "gtm.start_run", "Run research on Acme without adding it", company="Acme")
    run = _call(region, "GET", f"/agent/steps/{done['step']}", "dana")["run"]
    with workspace_scope.system():
        region["state"].execute(
            "UPDATE gtm_runs SET owner='', payload_json=(payload_json::jsonb || "
            '\'{"cost":{"micros":1250000}}\'::jsonb)::text WHERE id=?',
            (run["id"],),
        )
        token = bind_identity(None)
        try:
            assert followed.follow(context, "temp", run)["cost"] == 1.25
        finally:
            reset_identity(token)


def test_reuse_1_the_agent_adds_no_second_engine_rights_scheduler_or_search():
    services = ROOT / "src" / "pheasant" / "services"
    agent = [
        *services.glob("agent_*.py"),
        *services.glob("schedule_*.py"),
        services / "approvals.py",
        services / "workspace_agent.py",
        services / "my_agent.py",
        services / "asking_first.py",
    ]
    read = {path.name: path.read_text(encoding="utf-8") for path in agent}
    threads = {name for name, text in read.items() if re.search(r"Thread\(|PoolExecutor\(", text)}
    assert threads == {"agent_runs.py"}, "one bounded pool answers followed requests"
    assert not [
        name
        for name, text in read.items()
        if re.search(r"def (allowed|can)\((right|permission)", text)
    ]
    assert not [name for name, text in read.items() if re.search(r"SearxngSearch|ExaClient", text)]
    assert "run_engine" in read["schedule_runs.py"]
    assert "search_providers.provider_chain" in read["agent_web.py"]
    timed = {name for name, text in read.items() if re.search(r"time\.sleep\(|croniter", text)}
    assert timed == {"agent_runs.py"}, "it waits only while a caller follows a run"


def test_qa_1_the_suite_runs_on_the_model_free_defaults_and_ci_holds_no_paid_key():
    config = PheasantConfig()
    assert not config.search.embeddings.enabled and not config.models.chat
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert not re.search(r"secrets\.\w*(OPENAI|ANTHROPIC|VOYAGE|EXA|GEMINI)", workflow)
    defaults = (ROOT / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert 'setdefault("PHEASANT_DEFAULTS", "standalone")' in defaults


@pytest.mark.parametrize("schedules", ["off", "on", "at their limit"])
def test_sch_7_syncs_and_the_wiki_never_depend_on_schedules_or_use_one(desk, schedules):
    context = desk["context"]
    rules = context.config.agents
    before = rules.schedules_enabled
    rules.schedules_enabled = schedules != "off"
    body = {"task": "Tell me what is new", "rule": {"every": "day", "time": "08:00"}}

    def used() -> list[int]:
        with workspace_scope.system():
            return [
                int(desk["state"].rows(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"])
                for table in ("schedules", "schedule_runs", "run_jobs")
            ]

    try:
        with workspace_scope.system():
            agent_settings.update(context, {"schedules_per_person": 1}, "op")
            agent_settings._store(context, {"mode": run_store.RUNNING}, "op")
        if schedules == "at their limit":
            path = "/k/temp/schedules"
            card = _call(desk, "POST", path, "dana", body)["card"]
            _call(desk, "POST", path, "dana", {**body, "confirm": card["confirm"]})
            other = {**body, "task": "Another"}
            card = _call(desk, "POST", path, "dana", other)["card"]
            full = _call(desk, "POST", path, "dana", {**other, "confirm": card["confirm"]}, 409)
            assert "1" in full["detail"]
        held = used()
        _built(desk)
        assert "fifth day" in str(_page(desk))
        _write(desk, "ledger-2.md", "Harbor Ledger closes its books on the ninth day each month.")
        _sync(desk)
        _built(desk)
        assert "ninth day" in str(_page(desk))
        assert used() == held
    finally:
        rules.schedules_enabled = before
        with workspace_scope.system():
            agent_settings.update(context, {"schedules_per_person": 15}, "op")
            for table in ("schedule_runs", "schedules", "run_jobs"):
                desk["state"].execute(f"DELETE FROM {table}")


def test_sch_8_a_cause_reaches_a_background_sync_a_queued_one_and_a_child(monkeypatch):
    cause = change_events.Cause(root="schedule:s1", agent="dana")
    payload: dict[str, Any] = {}
    with change_events.caused_by(cause):
        later = background_target(change_events.current_cause)
        change_events.stamp_cause(payload)
        child = change_events.child_env()
    assert change_events.current_cause() is None
    assert later() == cause
    assert change_events.carried(payload[change_events.PAYLOAD_KEY]) == cause
    for name, value in child.items():
        monkeypatch.setenv(name, value)
    assert change_events.from_env() == cause


def test_a_held_item_is_named_a_day_before_it_is_gone(region, monkeypatch):
    from pheasant.services import holding

    said = {"text": "", "scope": "workspace"}
    before = _call(region, "POST", "/agent/talk", "dana", said)
    assert "deleted for good" not in str(before["parts"])
    monkeypatch.setattr(holding.store, "holds", lambda *_a, **_k: [{"label": "old-notes"}])
    told = _call(region, "POST", "/agent/talk", "dana", said)
    assert "Within a day this is deleted for good: old-notes." in str(told["parts"])
    assert "/agent?view=approvals" in str(told["parts"])


def test_web_3_it_does_asks_for_what_is_missing_or_names_the_right_that_stops_it(region):
    from pheasant.assistant import request_reader
    from pheasant.services import agent_actions, manage_more

    told = request_reader.system(manage_more.described())
    missing = [name for name in agent_actions.every() if f"- {name}: " not in told]
    assert not missing, "the model is never told of these"
    plan = {"kind": "do", "steps": [{"do": "sources.set_owner", "kb": "temp"}]}
    asks = _say(region, "Change the owner of a source", plan)["text"]
    refused = _say(
        region,
        "Make ann@example.com an Admin",
        {"kind": "do", "steps": [{"do": "access.give", "person": ANN, "role": "Admin"}]},
        who="eve",
    )["text"]
    assert asks == "Say the source."
    assert refused == "That needs the Contributor role here. An Admin can give it to you."


def test_api_3_every_answer_that_changed_something_carries_a_receipt_with_an_id(region):
    done = _press(region, _card(_found(region)))
    undone = _call(region, "POST", f"/agent/steps/{done['step']}/undo", "dana")
    for told in (done, undone):
        receipt = _call(region, "GET", f"/agent/steps/{told['step']}", "dana")
        assert receipt["id"] == told["step"] and receipt["state"] in ("done", "undone")
    asked = _say(region, "What is in Temp?", {"kind": "question"}, **TEMP)
    assert "receipt" not in asked, "a look changed nothing, so it has no receipt"


def test_gtm_1_its_routes_and_tools_are_the_ones_it_had(region):
    gtm = pytest.importorskip("pheasant_gtm")
    kept = json.loads((ROOT / "tests/fixtures/gtm_surface.json").read_text(encoding="utf-8"))
    app = region["client"].app
    paths = app.openapi()["paths"]
    routes = {f"{m.upper()} {p}" for p, ways in paths.items() for m in ways if "/gtm" in p}
    surface = json.loads((ROOT / "tests/fixtures/mcp_surface.json").read_text(encoding="utf-8"))
    assert gtm and set(kept["routes"]) <= routes
    assert set(kept["tools"]) <= set(surface["all"]["tools"])
