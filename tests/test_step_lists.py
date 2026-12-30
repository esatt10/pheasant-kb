# ruff: noqa: F811
from __future__ import annotations

import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.persistence import step_lists as store
from pheasant.persistence import workspace_scope
from pheasant.security import workers
from pheasant.services import kb_access, kb_scope, manage_talk, step_follow, step_runner
from tests.test_agent_sessions import _call, _card, _say, region, shared  # noqa: F401

pytestmark = pytest.mark.module_database
SOURCES = ("handbook", "support", "pricing", "guides")
SAY = "Change these things for me, please"


class Jobs:
    def __init__(self) -> None:
        self.states: dict[str, str] = {}

    def look(self, _context: Any, job: dict[str, Any]) -> step_follow.Seen:
        name = str(job["sources"][0]).partition("~")[2]
        state = self.states.get(name, step_follow.GOING)
        return step_follow.Seen(state, f"{name}: {state}")


@pytest.fixture
def lists(region: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    root = Path(region["tools"].services.config.pheasant.workspace_root)
    with workspace_scope.pool(), workspace_scope.system(), workers.act_as(workers.SYNCS):
        for name in SOURCES:
            (root / name).mkdir(parents=True, exist_ok=True)
            (root / name / "a.md").write_text(f"# {name}\n\nWords of {name}.\n", encoding="utf-8")
            region["tools"].register_source(
                "temp", name, "markdown_folder", path=str(root / name), include=["**/*.md"]
            )
    region["jobs"] = Jobs()
    monkeypatch.setattr(step_follow, "look", region["jobs"].look)
    monkeypatch.setattr(step_runner, "LOOK_SECONDS", 0.05)
    rules = region["client"].app.state.services.config.agents
    region["rules"] = rules
    before = rules.second_press, rules.runs_per_person
    rules.runs_per_person = 50
    yield region
    rules.second_press, rules.runs_per_person = before
    with workspace_scope.system():
        region["state"].execute("DELETE FROM agent_lists")
    _describe(region, "")


def _describe(region: dict[str, Any], text: str) -> None:
    region["client"].patch(
        "/knowledge-bases/temp", json={"description": text}, headers=region["dana"]
    )


def _ask(region: dict[str, Any], *steps: dict[str, Any], who: str = "dana") -> dict[str, Any]:
    given = [{"kb": "temp", **step} for step in steps]
    return _card(_say(region, SAY, {"kind": "do", "steps": given}, who=who))


def _change(
    region: dict[str, Any],
    card: dict[str, Any],
    do: str,
    who: str = "dana",
    status: int = 200,
    **more,
) -> dict[str, Any]:
    return _call(region, "POST", f"/agent/lists/{card['list']}", who, {"do": do, **more}, status)


def _press(region: dict[str, Any], card: dict[str, Any], **more: Any) -> dict[str, Any]:
    return _change(region, card, "press", approval=more.pop("approval", card["approval"]), **more)


def _read(region: dict[str, Any], card: dict[str, Any], wait: float = 0) -> dict[str, Any]:
    return _call(region, "GET", f"/agent/lists/{card['list']}?wait={wait}", "dana")


def _until(region: dict[str, Any], card: dict[str, Any], wanted: str) -> dict[str, Any]:
    until = time.monotonic() + 20
    while (now := _read(region, card))["state"] != wanted:
        assert time.monotonic() < until, now
        time.sleep(0.05)
    return now


def _states(now: dict[str, Any]) -> list[str]:
    return [one["state"] for one in now["steps"]]


def _paused(region: dict[str, Any], name: str) -> bool:
    with workspace_scope.system():
        rows = region["state"].rows(
            "SELECT config_json FROM sources WHERE name=?", (f"temp~{name}",)
        )
    return '"paused": true' in rows[0]["config_json"]


def _pause(name: str) -> dict[str, Any]:
    return {"do": "pause_source", "source": name}


def _resume(name: str) -> dict[str, Any]:
    return {"do": "resume_source", "source": name}


def _sync(name: str, **more: Any) -> dict[str, Any]:
    return {"do": "sync_source", "source": name, **more}


LET_IN = {"do": "add_member", "person": "kim@example.com"}


def _members(region: dict[str, Any]) -> str:
    context = region["client"].app.state.services
    with workspace_scope.system(), workers.act_as(workers.SYNCS):
        return str(kb_access.access_of(context, "temp"))


def test_run_1_five_undoable_changes_are_one_card_in_full_and_one_press(lists):
    card = _ask(lists, {"do": "set_description", "description": "Try-outs"}, *map(_pause, SOURCES))
    assert len(card["steps"]) == 5 and card["press_says"] == "Do 5 steps"
    for step in card["steps"]:
        assert step["rows"] and step["title"] and step["undo"] and step["state"] == "ready"
    now = _press(lists, card)
    assert now["state"] == "done" and _states(now) == ["done"] * 5
    assert all(_paused(lists, name) for name in SOURCES)
    assert all(step["step"] and step["can_undo"] for step in now["steps"])
    assert now["approval"] is None and not now["presses"]


def test_do_all_never_reaches_people_without_a_press_of_its_own(lists):
    card = _ask(lists, _pause("handbook"), LET_IN)
    body = {"action": card["action"], "code": card["code"], "then": card["then"]}
    body |= {"everything": True, "scope": "workspace", "conversation_id": card["session"]}
    done = _call(lists, "POST", "/agent/actions", "dana", body)
    [left] = done["parts"]
    assert _paused(lists, "handbook") and "kim@example.com" not in _members(lists)
    assert left["steps"][1]["press"] == "second" and left["presses"] == [2]
    assert left["approval"] != card["approval"]
    now = _press(lists, left)
    assert now["state"] == "done" and "kim@example.com" in _members(lists)
    _call(lists, "POST", f"/agent/steps/{now['steps'][1]['step']}/undo", "dana")


def test_one_press_covers_them_once_an_admin_says_so(lists):
    lists["rules"].second_press = False
    card = _ask(lists, _pause("support"), LET_IN)
    assert card["presses"] == [1, 2] and card["level"] == 4
    now = _press(lists, card)
    assert now["state"] == "done" and "kim@example.com" in _members(lists)
    _change(lists, card, "undo")
    assert "kim@example.com" not in _members(lists)


def test_perm_1_a_key_gets_no_step_through_that_it_could_not_do_alone(lists):
    key = lists["client"].post("/auth/keys", json={"name": "s", "days": 1}, headers=lists["dana"])
    lists["key"] = {"Authorization": f"Bearer {key.json()['key']}"}
    lists["rules"].second_press = False
    card = _ask(lists, _pause("pricing"), LET_IN)
    now = _press(lists, card, who="key")
    assert _states(now) == ["done", "ready"] and "kim@example.com" not in _members(lists)
    refused = _press(lists, now["part"], who="key", status=403)
    assert refused["code"] == "PERSON_NEEDED" and now["approval"] in str(refused)
    approve = {"approve": True, "everything": True}
    _call(lists, "POST", f"/approvals/{now['approval']}", "key", approve, 403)
    assert "kim@example.com" not in _members(lists)
    _change(lists, card, "stop", who="eve", status=404)
    assert lists["client"].get(f"/agent/lists/{card['list']}").status_code == 401


def test_perm_1_a_step_without_the_right_is_named_before_anything_starts(lists):
    reply = _say(
        lists,
        SAY,
        {"kind": "do", "steps": [{**_pause("guides"), "kb": "temp"}, {**LET_IN, "kb": "temp"}]},
        who="eve",
    )
    assert "action" not in [part["type"] for part in reply["parts"]]
    assert reply["parts"][-1]["tone"] == "problem"


def test_run_2_a_step_waits_until_the_one_before_has_ended_well(lists):
    card = _ask(lists, _sync("handbook"), _pause("handbook"), _pause("support"))
    assert [step["after"] for step in card["steps"]] == [[], [1], []]
    now = _press(lists, card)
    assert now["state"] == "working" and _states(now) == ["following", "ready", "done"]
    assert not _paused(lists, "handbook")
    lists["jobs"].states["handbook"] = step_follow.WELL
    now = _until(lists, card, "done")
    assert _paused(lists, "handbook") and _states(now) == ["done"] * 3


def test_run_2_a_step_after_a_failed_job_is_left_and_the_others_go_on(lists):
    lists["jobs"].states["handbook"] = step_follow.BADLY
    told = _resume("handbook") | {"after": [1], "if_fails": "go_on"}
    card = _ask(lists, _sync("handbook"), _pause("handbook"), _pause("pricing"), told)
    now = _press(lists, card)
    assert _states(now) == ["failed", "skipped", "done", "ready"] or now["state"] == "ended"
    now = _read(lists, card)
    assert now["steps"][1]["error"] == "This waits for step 1, which did not work."
    assert now["can_go_on"] and now["steps"][2]["state"] == "done"


def test_side_by_side_three_jobs_at_most(lists):
    card = _ask(lists, *map(_sync, SOURCES))
    now = _press(lists, card)
    assert _states(now) == ["following"] * 3 + ["ready"]
    assert len(lists["syncs"].started) == 3
    lists["jobs"].states |= dict.fromkeys(SOURCES, step_follow.WELL)
    assert _states(_until(lists, card, "done")) == ["done"] * 4
    assert len(lists["syncs"].started) == 4


def test_run_3_what_changed_since_the_card_waits_and_the_rest_goes_on(lists):
    described = {"do": "set_description", "description": "New words"}
    card = _ask(lists, described, _pause("support"))
    _describe(lists, "Somebody else wrote this")
    now = _press(lists, card)
    assert _states(now) == ["ready", "done"] and now["state"] == "waiting"
    first = now["steps"][0]
    assert first["changed"] and "Somebody else wrote this" in str(first["rows"])
    assert now["approval"] != card["approval"]
    assert _press(lists, card, status=409)["code"] == "APPROVAL_SETTLED"
    assert _press(lists, now["part"])["state"] == "done"


def test_run_4_a_cut_off_step_is_never_repeated_and_is_named(lists, monkeypatch):
    card = _ask(lists, _pause("handbook"), _pause("support"), _resume("handbook"))
    state = lists["state"]
    with workspace_scope.system():
        store.press(state, card["list"], [1, 2, 3], {"by": "dana@example.com"}, {})
        held, _ = store.claim(state, card["list"], "a-server-that-died")
        assert store.begin_step(state, held["id"], "a-server-that-died", 1)
        state.execute("UPDATE agent_lists SET updated_at='2026-01-01' WHERE id=?", (held["id"],))
    context = lists["client"].app.state.services
    with workspace_scope.system(), workers.act_as(workers.SYNCS):
        step_runner.advance(context, card["list"], here=True)
    now = _read(lists, card)
    assert _states(now) == ["unsure", "done", "skipped"] and not _paused(lists, "handbook")
    assert "Check it yourself" in now["steps"][0]["error"]
    now = _change(lists, card, "go_on", steps=[1])
    assert now["state"] == "done" and _states(now) == ["done"] * 3


def test_run_4_many_presses_do_each_step_once(lists, monkeypatch):
    done: list[str] = []
    real = manage_talk._DO["pause_source"]

    def counted(context: Any, action: dict[str, Any]) -> dict[str, Any]:
        done.append(action["source"])
        time.sleep(0.05)
        return real(context, action)

    monkeypatch.setitem(manage_talk._DO, "pause_source", counted)
    card = _ask(lists, *map(_pause, SOURCES))
    path, body = f"/agent/lists/{card['list']}", {"do": "press", "approval": card["approval"]}
    with ThreadPoolExecutor(6) as pool:
        codes = list(
            pool.map(
                lambda _n: lists["client"].post(path, json=body, headers=lists["dana"]).status_code,
                range(6),
            )
        )
    assert codes.count(200) == 1 and set(codes) == {200, 409}
    assert sorted(done) == sorted(f"temp~{name}" for name in SOURCES)


def test_run_5_stop_go_on_and_undo_all_backwards(lists):
    card = _ask(lists, _pause("support"), _sync("handbook"), _pause("handbook"))
    assert _press(lists, card)["state"] == "working"
    now = _change(lists, card, "stop")
    assert now["state"] == "stopped" and now["steps"][2]["state"] == "ready" and now["can_go_on"]
    lists["jobs"].states["handbook"] = step_follow.WELL
    now = _change(lists, card, "go_on")
    assert now["state"] == "done" and _paused(lists, "handbook")
    now = _change(lists, card, "undo")
    assert [one["n"] for one in now["undone"]] == [3, 1]
    assert [one["n"] for one in now["not_undone"]] == [2] and "Not undone" in now["says"]
    assert not _paused(lists, "handbook") and not _paused(lists, "support")


def test_deletes_ride_the_card_with_a_button_of_their_own(lists):
    gone = {"do": "remove_source"}
    card = _ask(lists, _pause("guides"), gone | {"source": "support"}, gone | {"source": "pricing"})
    assert [step["press"] for step in card["steps"]] == ["plain", "own", "own"]
    assert card["presses"] == [1]
    now = _press(lists, card)
    assert _states(now) == ["done", "ready", "ready"] and now["presses"] == [2, 3]
    listed = _call(lists, "GET", "/approvals", "dana")["approvals"]
    assert [one["id"] for one in listed if one.get("list") == card["list"]] == [now["approval"]]
    assert not [one for one in listed if one.get("of_list") == card["list"]]
    now = _press(lists, now["part"])
    assert now["state"] == "done"
    held = {one["label"] for one in _call(lists, "GET", "/held", "dana")["held"]}
    assert {"support", "pricing"} <= held
    back = _change(lists, card, "undo")
    assert len(back["undone"]) == 3


def test_an_unclear_step_offers_the_near_names_and_the_rest_can_go(lists):
    card = _ask(lists, _pause("handbook"), _pause("suport"))
    unclear = card["steps"][1]
    assert unclear["state"] == "unclear" and "suport" in unclear["problem"]
    assert unclear["options"][0]["label"] == "support" and card["press_says"]
    now = _change(lists, card, "fix", step=2, values=unclear["options"][0]["values"])
    assert now["id"] != card["list"] and _states(now) == ["ready", "ready"]
    assert _press(lists, now["part"])["state"] == "done" and _paused(lists, "support")
    assert _press(lists, card, status=409)["code"] == "APPROVAL_SETTLED"


def test_declining_changes_nothing(lists):
    card = _ask(lists, _pause("handbook"), _pause("support"))
    done = _call(lists, "POST", f"/approvals/{card['approval']}", "dana", {"approve": False})
    assert done["says"] == "Nothing was changed." and not _paused(lists, "handbook")
    assert _read(lists, card)["state"] == "ended"
    assert _press(lists, card, status=409)["code"] == "APPROVAL_SETTLED"


def test_mcp_1_a_run_of_an_agent_waits_until_its_last_step_is_settled(lists):
    steps = [{**_pause("handbook"), "kb": "temp"}, {**LET_IN, "kb": "temp"}]
    lists["model"].replies = [{"kind": "do", "steps": steps}]
    run = _call(lists, "POST", "/agent/runs", "dana", {"text": SAY})
    path = f"/agent/runs/{run['id']}"
    held = _call(lists, "GET", f"{path}?wait=30", "dana")
    assert held["state"] == "waiting" and held["approval"]
    yes = {"approve": True}
    _call(lists, "POST", f"/approvals/{held['approval']}", "dana", yes)
    still = _call(lists, "GET", path, "dana")
    assert still["state"] == "waiting" and still["approval"] != held["approval"]
    _call(lists, "POST", f"/approvals/{still['approval']}", "dana", yes)
    ended = _call(lists, "GET", path, "dana")
    assert ended["state"] == "done" and ended["receipt"]
    kb_scope.invalidate()
    assert "kim@example.com" in _members(lists)
    _call(lists, "POST", f"/agent/steps/{ended['receipt']}/undo", "dana")


def test_changes_without_asking_covers_every_undoable_step_and_no_other(lists):
    steps = [{**one, "kb": "temp"} for one in (_pause("handbook"), LET_IN, _pause("support"))]
    settings = {"without_asking": "changes"}
    reply = _say(lists, SAY, {"kind": "do", "steps": steps}, settings=settings)
    card = _card(reply)
    assert [one["state"] for one in card["steps"]] == ["done", "ready", "done"]
    assert "kim@example.com" not in _members(lists)
    reply = _say(lists, SAY, {"kind": "do", "steps": steps[::2]}, settings=settings)
    assert [part["type"] for part in reply["parts"]] == ["done", "done"]


def test_the_waiting_work_is_picked_up_after_a_restart(lists):
    card = _ask(lists, _sync("handbook"), _pause("handbook"))
    assert _press(lists, card)["state"] == "working"
    step_runner._unwatch(card["list"])
    lists["jobs"].states["handbook"] = step_follow.WELL
    assert step_runner.pick_up(lists["client"].app.state.services) >= 1
    until = time.monotonic() + 20
    while not _paused(lists, "handbook"):
        assert time.monotonic() < until
        time.sleep(0.05)
