from __future__ import annotations

import copy
import gc
import inspect
import pickle
import re
import time
import weakref
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from pheasant import extensions
from pheasant.assistant import request_reader
from pheasant.config.schema import PheasantConfig
from pheasant.extensions import Extension, changes_of, installed_extensions
from pheasant.mcp_server.tool_marks import CHANGES, REMOVES
from pheasant.security.permissions import HTTP_PERMISSIONS
from pheasant.security.tool_permissions import TOOL_PERMISSIONS
from pheasant.services import agent_actions, agent_parity, desk, manage_more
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


ROOT = Path(__file__).resolve().parents[1]
HOLE = "{}"


def _until(text: str, at: int, end: str) -> int:
    closes = {"(": ")", "{": "}", "[": "]"}
    while at < len(text) and text[at] != end:
        if text[at] in "\"'`":
            at = _string(text, at)[1]
        elif text[at] in closes:
            at = _until(text, at + 1, closes[text[at]]) + 1
        else:
            at += 1
    return at


def _string(text: str, at: int) -> tuple[str, int]:
    quote, at, out = text[at], at + 1, ""
    while at < len(text) and text[at] != quote:
        if quote == "`" and text.startswith("${", at):
            at = _until(text, at + 2, "}") + 1
            out += HOLE
        elif text[at] == "\\":
            at += 2
        else:
            out += text[at]
            at += 1
    return out, at + 1


def _app_calls(text: str) -> list[tuple[str, str]]:
    found = []
    for call in re.finditer(r"\brequest(?:<[^;=]*?>)?\(\s*(?=[\"\'`])", text):
        path, after = _string(text, call.end())
        given = text[after : _until(text, after, ")")]
        verb = re.search(r"\"(POST|PUT|PATCH|DELETE)\"", given)
        found.append((verb.group(1) if verb else "", path.partition("?")[0]))
    return found


def _same(path: str, route: str) -> bool:
    asked, held = path.strip("/").split("/"), route.strip("/").split("/")
    if asked[-1].endswith(HOLE) and asked[-1] != HOLE:
        asked[-1] = asked[-1].removesuffix(HOLE)
    if held[-1].endswith(":path}") and len(asked) > len(held):
        asked = asked[: len(held)]
    return len(asked) == len(held) and all(
        one == other or other.startswith("{") or one == HOLE
        for one, other in zip(asked, held, strict=True)
    )


def test_the_web_app_can_do_nothing_the_agent_does_not_know_about():
    files = [*ROOT.glob("ui/src/**/*.ts*"), *ROOT.glob("extensions/*/ui/**/*.ts*")]
    calls = [
        (file.name, verb, path)
        for file in files
        if "node_modules" not in file.parts
        for verb, path in _app_calls(file.read_text(encoding="utf-8"))
        if path.startswith("/")
    ]
    assert len(calls) > 200
    routes = set(HTTP_PERMISSIONS)
    for one in installed_extensions():
        routes |= set(one.http_permissions)
    routes |= {tuple(one.split(" ", 1)) for one in agent_parity.AT_SIGN_IN}
    routes |= {("GET", path) for path in ("/auth/config", "/auth/me", "/auth/keys")}
    known = set(agent_parity.covered(_covers())) | set(_kept()) | set(agent_parity.AT_SIGN_IN)
    unknown = []
    for file, verb, path in calls:
        reached = [r for r in routes if _same(path, r[1]) and (not verb or r[0] == verb)]
        private = verb and not any(f"{v} {route}" in known for v, route in reached)
        if not reached or private:
            unknown.append((file, verb or "any", path))
    assert not unknown, ADVICE


def test_a_private_ability_in_the_web_app_would_be_found():
    text = 'request<A<B>>(`/new/${encodeURIComponent(f("}"))}/go`, { method: "POST" })'
    assert _app_calls(text) == [("POST", "/new/{}/go")]
    assert _same("/new/{}/go", "/new/{name}/go") and not _same("/new/{}/go", "/new/{name}")


def test_perf_1_finding_an_action_and_checking_its_right_are_quick():
    words = [action.example for action in agent_actions.every().values()]
    openers = manage_more.openers()
    started = time.perf_counter()
    for said in words:
        request_reader.weigh(said, "", None, openers)
    assert (time.perf_counter() - started) / len(words) < 0.1
    slowest = 0.0
    for name in agent_actions.every():
        started = time.perf_counter()
        agent_actions.require(name)
        slowest = max(slowest, time.perf_counter() - started)
    assert slowest < 0.05


def _used_and_dropped() -> Any:
    config = PheasantConfig()
    desk.of(config).calls["tune"] = lambda: {"config": config}
    assert desk.of(config) is desk.of(copy.copy(config)) is desk.of(copy.deepcopy(config))
    assert desk.of(pickle.loads(pickle.dumps(config))).calls == {}  # noqa: S301
    assert "_pheasant_desk" not in str(config.model_dump(mode="json"))
    return weakref.ref(config)


def test_an_app_that_is_gone_is_not_held_by_its_desk():
    gone = _used_and_dropped()
    gc.collect()
    assert gone() is None
