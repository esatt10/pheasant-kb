# ruff: noqa: F811
from __future__ import annotations

from collections import Counter
from dataclasses import fields
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.services import setting_catalog as catalog
from pheasant.services.errors import ServiceError
from tests.test_agent_approvals import _mcp
from tests.test_agent_sessions import _call, region, shared  # noqa: F401

pytestmark = pytest.mark.module_database


def _find(region: dict[str, Any], words: str, who: str = "op") -> list[dict[str, Any]]:
    return _call(region, "GET", f"/admin/settings?q={words}", who)["settings"]


def test_adm_1_no_screen_has_more_than_fifteen_settings(region):
    told = _call(region, "GET", "/admin/settings", "op")
    assert [area["id"] for area in told["areas"]] == [area[0] for area in catalog.AREAS]
    assert len(told["areas"]) == 7
    counts = Counter(one["page"] for one in told["settings"])
    assert max(counts.values()) <= catalog.MOST_ON_A_PAGE, counts
    pages = {page.id for page in catalog.PAGES}
    for one in told["settings"]:
        assert one["page"] in pages and one["says"].endswith(".") and one["label"], one
        assert {"value", "default", "origin", "changed"} <= set(one)


def test_adm_1_every_changeable_setting_is_on_the_list():
    from pheasant.config.live_sources import LiveSearchSettings
    from pheasant.security import content_guard
    from pheasant.services import (
        agent_settings,
        answer_reuse,
        artifact_settings,
        region_controls,
        search_providers,
        web_research,
    )

    known = {
        "agents": agent_settings.CHANGEABLE,
        "answer_reuse": answer_reuse.CHANGEABLE,
        "artifacts": artifact_settings._TYPES,
        "region_controls": set(region_controls.FIELDS) - {"suspended", "reason"},
        "web_search": search_providers.CHANGEABLE,
        "web_research": web_research.CHANGEABLE,
        "content_guard": content_guard.CHANGEABLE,
        "live_sources": [item.name for item in fields(LiveSearchSettings)],
    }
    listed: dict[str, set[str]] = {}
    for item in catalog.ITEMS:
        listed.setdefault(item.section, set()).add(item.key)
    for section, keys in known.items():
        assert listed[section] == set(keys), section


def test_adm_2_search_finds_every_setting_by_its_name_and_by_common_words(region):
    everything = _find(region, "")
    for one in everything:
        assert one["name"] in {hit["name"] for hit in _find(region, one["name"])}
    for words, wanted in {
        "internet": "web_research.mode",
        "trash": "agents.hold_days",
        "budget": "region_controls.monthly_spend_limit",
        "pii": "content_guard.enabled",
        "logout": "session_policy.session_hours",
        "cron": "agents.schedules_per_person",
        "llm": "model_defaults.chat",
        "cache": "answer_reuse.mode",
    }.items():
        assert wanted in {hit["name"] for hit in _find(region, words)}, words


def test_a_change_shows_where_it_comes_from_and_reset_takes_it_back(region):
    body = {"name": "agents.hold_days", "value": 30}
    changed = _call(region, "PUT", "/admin/settings", "op", body)
    assert (changed["value"], changed["origin"], changed["default"]) == (30, "workspace", 14.0)
    assert _call(region, "GET", "/held", "dana")["days"] == 30
    reset = {"name": "agents.hold_days", "value": None}
    back = _call(region, "PUT", "/admin/settings", "op", reset)
    assert (back["value"], back["origin"], back["changed"]) == (14.0, "built_in", False)


@pytest.mark.parametrize(
    ("name", "value"),
    (
        ("web_research.max_pages", 3),
        ("answer_reuse.ttl_seconds", 7200),
        ("artifacts.retention_days", 40),
        ("live_sources.max_results", 5),
        ("content_guard.enabled", True),
        ("region_controls.max_concurrent_answers", 9),
        ("session_policy.session_hours", 4),
        ("sync_schedule.default_source_interval_seconds", 7200),
        ("web_search.exa_workspace_monthly_cap_dollars", 12.5),
    ),
)
def test_every_section_is_written_through_the_one_list(region, name, value):
    changed = _call(region, "PUT", "/admin/settings", "op", {"name": name, "value": value})
    assert (changed["value"], changed["origin"]) == (value, "workspace")
    back = _call(region, "PUT", "/admin/settings", "op", {"name": name, "value": None})
    assert back["value"] == back["default"]


def test_a_session_default_is_locked_and_unlocked_without_losing_its_value(region):
    name = "agent_session.length"
    put = {"name": name, "value": "short", "locked": True}
    assert _call(region, "PUT", "/admin/settings", "op", put)["origin"] == "lock"
    freed = _call(region, "PUT", "/admin/settings", "op", {"name": name, "locked": False})
    assert (freed["value"], freed["origin"]) == ("short", "workspace")
    _call(region, "PUT", "/admin/settings", "op", {"name": name, "value": None})


def test_only_who_may_change_a_setting_changes_it(region):
    body = {"name": "agents.hold_days", "value": 1}
    for who in ("dana", "eve"):
        _call(region, "PUT", "/admin/settings", who, body, 403)
        locks = {"name": "agent_session.web", "locked": True}
        _call(region, "PUT", "/admin/settings", who, locks, 403)
        old = {"settings": {"web": "on"}, "locked": []}
        _call(region, "PUT", "/agent/session-settings", who, old, 403)
        given = {"action": "set", **body}
        assert "error" in _mcp(region, who, "admin_settings", given)
    for path in ("/admin/settings", "/admin/needs"):
        _call(region, "GET", path, "eve", status=403)
    assert region["client"].get("/admin/settings").status_code == 401
    unknown = {"name": "agents.hold_day", "value": 1}
    assert "agents.hold_days" in str(_call(region, "PUT", "/admin/settings", "op", unknown, 422))


def test_the_tool_reads_and_changes_the_same_list(region):
    found = _mcp(region, "op", "admin_settings", {"action": "find", "query": "trash"})
    assert "error" not in found, found
    assert found["settings"] == _find(region, "trash")
    given = {"action": "set", "name": "agents.delete_batch", "value": 50}
    assert _mcp(region, "op", "admin_settings", given)["value"] == 50
    given = {"action": "reset", "name": "agents.delete_batch"}
    assert _mcp(region, "op", "admin_settings", given)["value"] == 500
    needs = _mcp(region, "op", "admin_settings", {"action": "needs"})
    assert needs == _call(region, "GET", "/admin/needs", "op") and needs["unread"] == []


def test_what_needs_an_admin_is_said_first_when_urgent(region, monkeypatch):
    from pheasant.services import admin_needs

    def broken(_context: Any) -> None:
        raise RuntimeError("no")

    def refused(_context: Any) -> None:
        raise ServiceError("off here")

    checks = (
        ("settings.manage", lambda _c: admin_needs._need("later", "Later", "/admin")),
        ("settings.manage", broken),
        ("settings.manage", refused),
        ("settings.manage", lambda _c: admin_needs._need("now", "Now", "/admin", True)),
    )
    monkeypatch.setattr(admin_needs, "CHECKS", checks)
    told = _call(region, "GET", "/admin/needs", "op")
    assert [one["name"] for one in told["needs"]] == ["now", "later"]
    assert told["unread"] == ["broken"]
