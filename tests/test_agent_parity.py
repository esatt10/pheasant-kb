from __future__ import annotations

import inspect
from dataclasses import replace
from typing import Any

import pytest

from pheasant import extensions
from pheasant.extensions import Extension, changes_of, installed_extensions
from pheasant.mcp_server.tool_marks import CHANGES, REMOVES
from pheasant.security.permissions import HTTP_PERMISSIONS
from pheasant.security.tool_permissions import TOOL_PERMISSIONS
from pheasant.services import agent_actions, agent_parity
from pheasant.services.agent_built_in import offered

ADVICE = (
    "The agent has no action for these. Add one in services/agent_*.py whose covers names them, "
    "or, when it must stay with the person, a line with the reason in services/agent_parity.py."
)


def _offered() -> set[str]:
    found = {f"{verb} {path}" for verb, path in HTTP_PERMISSIONS if verb != "GET"}
    for one in installed_extensions():
        found |= changes_of(one)
    return found | CHANGES | REMOVES


def _kept() -> dict[str, str]:
    kept = agent_parity.stays()
    for one in installed_extensions():
        kept.update(one.person_only)
    return kept


def _covers() -> dict[str, tuple[str, ...]]:
    return {name: action.covers for name, action in agent_actions.every().items()}


def _rights() -> dict[str, str]:
    held = {f"{verb} {path}": right for (verb, path), right in HTTP_PERMISSIONS.items()}
    held.update(TOOL_PERMISSIONS)
    for one in installed_extensions():
        held.update({f"{verb} {path}": r for (verb, path), r in one.http_permissions.items()})
        held.update(one.mcp_permissions)
    return held


def test_every_change_in_the_app_is_an_action_or_says_why_it_stays_with_the_person():
    assert not agent_parity.unaccounted(_offered(), _covers(), _kept()), ADVICE


def test_no_action_or_reason_names_a_route_or_tool_that_is_gone():
    assert not agent_parity.stale(_offered(), _covers(), _kept())


def test_nothing_is_both_an_action_and_kept_with_the_person():
    assert not set(agent_parity.covered(_covers())) & set(_kept())


def test_a_new_route_without_an_action_is_found():
    offered_now = _offered() | {"POST /brand-new"}
    assert agent_parity.unaccounted(offered_now, _covers(), _kept()) == ["POST /brand-new"]


def test_an_action_asks_for_the_right_its_route_asks_for():
    rights, loose = _rights(), []
    for name, action in agent_actions.every().items():
        wanted = {rights[one] for one in action.covers if one in rights and " " in one}
        if wanted and action.right not in wanted and name not in agent_parity.STRICTER:
            loose.append((name, action.right, sorted(wanted)))
    assert not loose


def test_a_stricter_action_says_so_only_while_it_is_stricter():
    rights, known = _rights(), agent_actions.every()
    for name in agent_parity.STRICTER:
        assert any(rights.get(one) != known[name].right for one in known[name].covers), name


def test_every_action_says_what_a_person_needs_to_know():
    for name, action in agent_actions.every().items():
        assert action.does and action.area and action.example, name
        if action.level > agent_actions.LOOK:
            assert action.undo, name
        if action.level == agent_actions.DELETE and name not in ("wiki.remove", "delete_many"):
            assert action.undo.startswith("No undo") or action.undo, name


def test_every_action_is_listed_with_its_cost_and_whether_it_can_be_scheduled():
    listed = {one["name"]: one for one in agent_actions.listing()["actions"]}
    assert set(listed) == set(agent_actions.every())
    assert listed["models.embedding"]["cost"] and not listed["models.embedding"]["can_be_scheduled"]
    assert listed["sources.recheck"]["can_be_scheduled"]


def test_ext_1_an_extension_with_an_undeclared_change_stops_the_start(monkeypatch):
    made = Extension(
        id="notes",
        api_version=1,
        http_permissions={
            ("GET", "/notes"): "knowledge.use",
            ("POST", "/notes"): "artifacts.manage",
        },
        mcp_permissions={"read_note": "knowledge.use", "write_note": "artifacts.manage"},
        mcp_reads=("read_note",),
    )
    assert extensions.undeclared_changes(made) == ["POST /notes", "write_note"]
    action = replace(offered()["saved.write"], name="write", covers=("POST /notes", "write_note"))
    assert extensions.undeclared_changes(replace(made, chat_actions=(action,))) == []
    explained = {"POST /notes": "typed by hand", "write_note": "typed by hand"}
    assert extensions.undeclared_changes(replace(made, person_only=explained)) == []
    gone = replace(made, chat_actions=(action,), person_only={"POST /gone": "x"})
    assert extensions.undeclared_changes(gone) == ["POST /gone (not one of its routes or tools)"]

    class Entry:
        name = "notes"

        def load(self) -> Any:
            return lambda: made

    monkeypatch.setattr(extensions, "entry_points", lambda **_: [Entry()])
    with pytest.raises(RuntimeError, match="POST /notes"):
        inspect.unwrap(installed_extensions)()


def test_ext_1_what_the_first_extensions_declare():
    for package in ("pheasant_gtm", "pheasant_capture", "pheasant_workplace"):
        pytest.importorskip(package)
    names = {one.id: {a.name for a in one.chat_actions} for one in installed_extensions()}
    assert {"add_company", "remove_company", "write_brief", "review_run"} <= names["gtm"]
    assert {"forget_history", "remove_page", "clear_agent_searches"} <= names["capture"]
    assert {"unlink", "settings", "messages"} <= names["workplace"]
    assert agent_actions.of("gtm.remove_company").level == agent_actions.DELETE
