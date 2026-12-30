# ruff: noqa: F811
from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.assistant import set_words
from pheasant.persistence import workspace_scope
from pheasant.services import action_sets
from tests.test_agent_sessions import _call, _card, _say, region, shared  # noqa: F401
from tests.test_step_lists import _pause, _paused, _press, _until, lists  # noqa: F401

pytestmark = pytest.mark.module_database
PAGE = {"tab": "sources", "knowledge_base": "temp"}
OPEN = [{"kind": "source", "id": "handbook"}]
PAUSE = [{"do": "pause_source", "source": "{source}"}]
CALM = {
    "name": "Calm it down",
    "about": "Pause a source and say so",
    "steps": [
        *PAUSE,
        {"do": "set_description", "kb": "temp", "description": "{source} rests", "after": [1]},
    ],
}


@pytest.fixture
def sets(lists: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield lists
    with workspace_scope.system():
        for table in ("action_set_versions", "action_sets"):
            lists["state"].execute(f"DELETE FROM {table}")
        lists["state"].execute("UPDATE sources SET last_status='healthy'")


def _save(region: dict[str, Any], who: str = "dana", status: int = 200, **more: Any) -> Any:
    return _call(region, "POST", "/agent/sets", who, {**CALM, **more}, status)


def _run(
    region: dict[str, Any], named: str, who: str = "dana", status: int = 200, **more: Any
) -> dict[str, Any]:
    body = {"knowledge_base": "temp", **more}
    return _call(region, "POST", f"/agent/sets/{named}/run", who, body, status)


def _listed(region: dict[str, Any], who: str = "dana", query: str = "") -> dict[str, Any]:
    found = _call(region, "GET", f"/agent/sets{query}", who)["sets"]
    return {one["name"]: one for one in found}


def _fail(region: dict[str, Any], *names: str) -> None:
    with workspace_scope.system():
        for name in names:
            region["state"].execute(
                "UPDATE sources SET last_status='failed' WHERE name=?", (f"temp~{name}",)
            )


def test_set_1_a_set_saved_in_the_editor_runs_from_the_open_item(sets):
    held = _save(sets)
    assert held["version"] == 1 and held["origin"] == "mine" and held["tab"] == "sources"
    assert held["blanks"] == [{"name": "source", "label": "source", "from": "page"}]
    assert held["steps"][0]["with"][0]["value"] == "the open source"
    card = _run(sets, held["id"], page={**PAGE, "open": OPEN})
    assert sets["model"].asked == [] and card["state"] == "waiting"
    assert [one["title"] for one in card["steps"]] == [
        "Pause syncing handbook",
        "Change what Temp says it is",
    ]
    assert card["steps"][1]["after"] == [1]
    _press(sets, card)
    _until(sets, card, "done")
    assert _paused(sets, "handbook")
    after = _call(sets, "GET", f"/agent/sets/{held['id']}", "dana")
    assert after["runs"] == 1 and after["last_run_at"]


def test_set_1_a_finished_request_is_kept_in_words_with_its_open_item_as_a_blank(sets):
    page = {**PAGE, "picked": [*OPEN, {"kind": "source", "id": "support"}]}
    card = _card(_say(sets, "Pause these", page=page))
    session = card["session"]
    _press(sets, card)
    _until(sets, card, "done")
    asked = _card(_say(sets, "Save that as Quiet sources", conversation_id=session))
    assert asked["title"] == "Keep these steps as Quiet sources"
    assert "the open source" in asked["rows"][-2]["value"]
    body = {"action": asked["action"], "code": asked["code"], "scope": "workspace"}
    done = _call(sets, "POST", "/agent/actions", "dana", {**body, "conversation_id": session})
    assert done["can_undo"]
    held = _listed(sets)["Quiet sources"]
    [step] = held["steps"]
    assert step["do"] == "pause_source" and step["values"] == {"source": "{source}"}
    again = _run(sets, "quiet-sources", values={"source": ["guides", "pricing"]})
    assert [one["title"] for one in again["steps"]] == [
        "Pause syncing guides",
        "Pause syncing pricing",
    ]
    _call(sets, "POST", f"/agent/steps/{done['step']}/undo", "dana")
    assert "Quiet sources" not in _listed(sets)


def test_set_1_a_list_is_kept_by_its_id_and_every_version_stays(sets):
    card = _card(_say(sets, "Pause this", page={**PAGE, "open": OPEN}))
    held = _call(sets, "POST", "/agent/sets", "dana", {"name": "Rest", "from_list": card["list"]})
    path = f"/agent/sets/{held['id']}"
    changed = _call(sets, "PUT", path, "dana", {"version": 1, "name": "Rest now"})
    assert changed["version"] == 2 and changed["slug"] == "rest-now"
    assert [one["name"] for one in changed["versions"]] == ["Rest now", "Rest"]
    assert _call(sets, "PUT", path, "dana", {"version": 1, "about": "x"}, 409)["code"] == (
        "ACTION_SET_CHANGED"
    )
    _call(sets, "DELETE", path, "dana")
    assert "Rest now" not in _listed(sets)
    assert "Rest now" in _listed(sets, query="?away=true")
    assert _call(sets, "POST", f"{path}/bring-back", "dana")["name"] == "Rest now"


def test_set_2_sharing_shares_the_steps_and_never_the_right(sets):
    held = _save(sets)
    path = f"/agent/sets/{held['id']}"
    _call(sets, "GET", path, "eve", status=404)
    _call(sets, "POST", f"{path}/share", "dana", {"knowledge_base": "temp"})
    seen = _listed(sets, "eve")["Calm it down"]
    assert seen["origin"] == "shared" and seen["can_edit"] is False
    assert seen["not_allowed"] == [1, 2]
    card = _run(sets, held["id"], who="eve", page={**PAGE, "open": OPEN})
    assert card["list"] is None and not _paused(sets, "handbook")
    for verb, more in (("PUT", {"name": "Mine"}), ("DELETE", None)):
        _call(sets, verb, path, "eve", more, 404)
    _call(sets, "POST", f"{path}/share", "eve", {}, 403)
    _call(sets, "POST", f"{path}/share", "dana", {})
    assert "Calm it down" not in _listed(sets, "eve")


def test_set_2_nobody_signed_out_reaches_a_set(sets):
    held = _save(sets)
    for verb, path in (
        ("GET", "/agent/sets"),
        ("POST", "/agent/sets"),
        ("GET", f"/agent/sets/{held['id']}"),
        ("POST", f"/agent/sets/{held['id']}/run"),
        ("DELETE", f"/agent/sets/{held['id']}"),
    ):
        assert sets["client"].request(verb, path, json={}).status_code in (401, 403), path


def test_set_4_an_action_that_changed_stops_the_set_and_says_so(sets, monkeypatch):
    held = _save(sets)
    monkeypatch.setattr(action_sets, "mark_of", lambda do: f"new {do}")
    told = _listed(sets)["Calm it down"]
    assert told["problem"] == "What step 1 does changed since the set was saved."
    refused = _run(sets, held["id"], page={**PAGE, "open": OPEN}, status=409)
    assert refused["code"] == "ACTION_SET_BROKEN"
    said = _say(sets, "Run Calm it down", page={**PAGE, "open": OPEN})
    assert "does not run" in said["text"] and not _paused(sets, "handbook")


def test_set_4_an_action_that_is_gone_stops_the_set_too(sets):
    held = _save(sets)
    with workspace_scope.system():
        sets["state"].execute(
            "UPDATE action_set_versions SET steps_json=? WHERE set_id=?",
            ('[{"do": "gone.away"}]', held["id"]),
        )
    told = _listed(sets)["Calm it down"]
    assert "not here any more" in told["problem"]
    assert _run(sets, held["id"], status=409)["code"] == "ACTION_SET_BROKEN"


def test_a_ready_set_finds_what_failed_by_itself_and_is_offered_only_then(sets):
    ready = "ready:read-failed-again"
    offers = _call(sets, "POST", "/agent/talk", "dana", {"page": PAGE})["page"]["offers"]
    assert ready not in [one.get("set") for one in offers]
    assert "nothing to do" in _run(sets, ready, status=422)["detail"]
    _fail(sets, "support", "pricing")
    offers = _call(sets, "POST", "/agent/talk", "dana", {"page": PAGE})["page"]["offers"]
    assert offers[0] == {"label": "Read again whatever failed", "set": ready}
    card = _run(sets, ready)
    assert [one["title"] for one in card["steps"]] == ["Sync pricing now", "Sync support now"]


@pytest.mark.parametrize(
    "said",
    (
        "Run Calm it down",
        "calm it down",
        "Please run my set Calm it down now",
    ),
)
def test_a_set_runs_by_its_name_without_a_model(sets, said):
    _save(sets)
    card = _card(_say(sets, said, page={**PAGE, "open": OPEN}))
    assert sets["model"].asked == [] and card["set"] and len(card["steps"]) == 2
    named = _card(_say(sets, f"{said} for support", page=PAGE))
    assert named["steps"][0]["title"] == "Pause syncing support"


def test_a_set_without_its_item_asks_for_it(sets):
    held = _save(sets)
    refused = _run(sets, held["id"], status=422)
    assert refused["code"] == "ACTION_SET_NEEDS_VALUE" and "which source" in refused["detail"]
    told = _say(sets, "Run Calm it down", page=PAGE)
    assert "Say which source" in told["text"]


@pytest.mark.parametrize(
    ("change", "says"),
    (
        ({"steps": []}, "at least one step"),
        ({"steps": PAUSE * 11}, "at most 10"),
        ({"steps": [{"do": "fly_away"}]}, "no action called"),
        ({"steps": [{"do": "pause_source", "source": "{moon}"}]}, "no blank called moon"),
        ({"steps": [{"do": "pause_source", "colour": "red"}]}, "does not take colour"),
        ({"steps": [{**PAUSE[0], "after": [2]}]}, "can only wait"),
        ({"name": " "}, "Give the set a name"),
        ({"tab": "nowhere"}, "no tab called"),
    ),
)
def test_a_set_that_cannot_work_is_refused(sets, change, says):
    assert says in _save(sets, status=422, **change)["detail"]


def test_a_name_is_taken_once_for_each_person(sets):
    _save(sets)
    assert _save(sets, status=409)["code"] == "ACTION_SET_NAME_TAKEN"
    assert _save(sets, who="op")["origin"] == "mine"


@pytest.mark.parametrize(
    ("said", "name"),
    (
        ("Save that as Refresh an account", "Refresh an account"),
        ("save these steps as a set called Monday", "Monday"),
        ("Save that as a report called Supplier risk", None),
        ("Save that as a page", None),
        ("Save https://example.com", None),
    ),
)
def test_saving_a_set_in_words_leaves_reports_alone(said, name):
    assert set_words.saved_as(said) == name


def test_names_are_found_only_when_the_whole_message_is_about_them():
    names = ["Refresh an account", "Tidy"]
    assert set_words.runs("run refresh an account for Acme and Globex", names) == (
        "Refresh an account",
        "Acme and Globex",
    )
    assert set_words.runs("Tidy up the handbook", names) is None
    assert set_words.runs("How do I refresh an account?", names) is None
    assert set_words.several("Acme, Globex and Initech") == ["Acme", "Globex", "Initech"]
