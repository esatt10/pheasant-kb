# ruff: noqa: F811
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.persistence import approvals as store
from pheasant.persistence import workspace_scope
from pheasant.security import workers
from pheasant.services import deleting, holding
from tests.test_agent_sessions import (  # noqa: F401
    _call,
    _card,
    _press,
    _say,
    region,
    shared,
)

pytestmark = pytest.mark.module_database
MANY = "delete_many"


@pytest.fixture
def notes(region: dict[str, Any]) -> Iterator[dict[str, Any]]:
    folder = Path(region["tools"].services.config.pheasant.workspace_root) / "scratch"
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.md"):
        old.unlink()
    region["folder"] = folder
    yield region
    with workspace_scope.system():
        region["state"].execute("DELETE FROM held_removals")
        region["state"].execute("DELETE FROM agent_approvals")
        region["state"].execute("DELETE FROM archived_documents")


def _fill(region: dict[str, Any], count: int, name: str = "note") -> None:
    for n in range(count):
        (region["folder"] / f"{name}-{n:03}.md").write_text(f"# Note {n}\n\nWords of note {n}.\n")
    with workspace_scope.pool(), workspace_scope.system(), workers.act_as(workers.SYNCS):
        region["tools"].register_source(
            "temp", "scratch", "markdown_folder", path=str(region["folder"]), include=["**/*.md"]
        )
    _sync(region)


def _sync(region: dict[str, Any]) -> None:
    with workspace_scope.system(), workers.act_as(workers.SYNCS):
        region["tools"].engine.sync_source("temp~scratch", "incremental")


def _held(region: dict[str, Any]) -> set[str]:
    with workspace_scope.system():
        rows = region["state"].rows(
            "SELECT relative_path FROM artifacts WHERE source_id='temp~scratch'"
        )
    return {str(row["relative_path"]) for row in rows}


def _delete_all(region: dict[str, Any], **more: Any) -> dict[str, Any]:
    step = {"do": MANY, "kb": "temp", "what": "documents", **more}
    return _card(_say(region, "@agent delete them", {"kind": "do", "steps": [step]}))


def _mcp(region: dict[str, Any], who: str, tool: str, given: dict[str, Any]) -> dict[str, Any]:
    reply = region["client"].post(
        "/mcp/",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": given},
        },
        headers={**region[who], "accept": "application/json, text/event-stream"},
    )
    assert reply.status_code == 200, reply.text
    body = reply.text
    if "data:" in body:
        body = next(line[5:].strip() for line in body.splitlines() if line.startswith("data:"))
    result = json.loads(body)["result"]
    text = result["content"][0]["text"]
    return {"error": text} if result.get("isError") else json.loads(text)


def test_del_1_every_matching_item_is_counted_and_named(notes):
    _fill(notes, 230)
    card = _delete_all(notes)
    assert card["title"] == "Delete 230 documents" and card["total"] == 230
    path = f"/approvals/{card['approval']}"
    first = _call(notes, "GET", path, "dana")
    rest = _call(notes, "GET", f"{path}?after={first['next']}", "dana")
    named = [one["label"] for one in (*first["named"], *rest["named"])]
    assert first["total"] == 230 and len(set(named)) == 230 and rest["next"] is None
    assert len(_held(notes)) == 230


def test_del_1_nine_hundred_show_as_nine_hundred():
    items = [deleting.Item(holding.DOCUMENT, str(n), f"n/{n}", "v", "temp") for n in range(900)]
    assert deleting.counted(items) == "900 documents"


def test_ui_2_the_card_says_when_it_is_gone_for_good_and_a_press_can_be_taken_back(notes):
    _fill(notes, 3)
    card = _delete_all(notes)
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert "14 days" in rows["After"] and card["danger"] and card["warnings"]
    done = _call(notes, "POST", f"/approvals/{card['approval']}", "dana", {"approve": True})
    assert done["deleted"] == 3 and _held(notes) == set()
    held = _call(notes, "GET", "/held", "dana")
    assert len(held["held"]) == 3 and held["days"] == 14
    assert _call(notes, "GET", "/held", "op")["held"] == []
    again = _call(notes, "POST", f"/approvals/{card['approval']}", "dana", {"approve": True}, 409)
    assert again["code"] == "APPROVAL_SETTLED"
    _call(notes, "POST", f"/agent/steps/{done['step']}/undo", "dana")
    _sync(notes)
    assert len(_held(notes)) == 3 and _call(notes, "GET", "/held", "dana")["held"] == []


def test_del_2_a_changed_item_is_not_deleted_and_is_named(notes):
    _fill(notes, 3)
    card = _delete_all(notes)
    (notes["folder"] / "note-001.md").write_text("# Note 1\n\nSomebody changed this.\n")
    _sync(notes)
    done = _press(notes, card)
    assert (done["deleted"], done["left_out"]) == (2, 1)
    assert "scratch/note-001.md (changed since the card)" in done["says"]
    assert _held(notes) == {"note-001.md"}


def test_del_3_a_crash_halfway_resumes_without_repeating(notes, monkeypatch):
    _fill(notes, 5)
    card = _delete_all(notes)
    monkeypatch.setattr(deleting, "SLICE", 2)
    real, calls = deleting._take, []

    def dies(context: Any, kind: str, rows: list[Any], *rest: Any) -> None:
        calls.append([row["target"] for row in rows])
        real(context, kind, rows, *rest)
        if len(calls) == 2:
            raise RuntimeError("the server went away")

    monkeypatch.setattr(deleting, "_take", dies)
    with pytest.raises(RuntimeError):
        _press(notes, card)
    assert len(_held(notes)) == 1
    done = _press(notes, card)
    assert done["deleted"] == 5 and _held(notes) == set()
    assert sum(len(one) for one in calls) == 5


def test_a_long_list_goes_in_parts_one_press_each(notes):
    config = notes["tools"].services.config
    before, config.agents.delete_batch = config.agents.delete_batch, 2
    notes["client"].app.state.services.config.agents.delete_batch = 2
    try:
        _fill(notes, 3)
        card = _delete_all(notes)
        assert "2 parts" in str(card["rows"])
        path = f"/approvals/{card['approval']}"
        first = _call(notes, "POST", path, "dana", {"approve": True})
        assert (first["deleted"], first["left"]) == (2, 1) and len(_held(notes)) == 1
        last = _call(notes, "POST", path, "dana", {"approve": True})
        assert (last["deleted"], last["left"]) == (3, 0) and _held(notes) == set()
    finally:
        config.agents.delete_batch = before
        notes["client"].app.state.services.config.agents.delete_batch = before


def test_api_2_a_key_and_an_agent_cannot_approve(notes):
    _fill(notes, 2)
    card = _delete_all(notes)
    path, yes = f"/approvals/{card['approval']}", {"approve": True}
    key = notes["client"].post(
        "/auth/keys", json={"name": "script", "days": 1}, headers=notes["dana"]
    )
    notes["key"] = {"Authorization": f"Bearer {key.json()['key']}"}
    refused = _call(notes, "POST", path, "key", yes, 403)
    assert refused["code"] == "PERSON_NEEDED" and card["approval"] in str(refused)
    assert _press(notes, card, "key", 403)["code"] == "PERSON_NEEDED"
    for who in ("token", "op", "eve"):
        _call(notes, "POST", path, who, yes, 404)
    assert notes["client"].post(path, json=yes).status_code == 401
    told = _mcp(notes, "dana", "agent_session", {"action": "approval", "id": card["approval"]})
    assert told["can_press"] is False and told["total"] == 2
    assert len(_held(notes)) == 2
    declined = _call(notes, "POST", path, "dana", {"approve": False})
    assert declined["state"] == "declined" and len(_held(notes)) == 2
    assert _call(notes, "POST", path, "dana", yes, 409)["code"] == "APPROVAL_SETTLED"


def test_mcp_2_and_mcp_3_a_delete_tool_waits_with_a_link(notes):
    _fill(notes, 2)
    given = {"knowledge_base": "temp", "documents": ["note-000.md"]}
    asked = _mcp(notes, "dana", "archive_documents", given)
    assert asked["status"] == "waiting_for_approval" and len(_held(notes)) == 2
    assert asked["link"].endswith(f"/agent?approval={asked['approval']}")
    listed = _mcp(notes, "dana", "agent_session", {"action": "approvals"})["approvals"]
    assert [one["id"] for one in listed] == [asked["approval"]]
    done = _call(notes, "POST", f"/approvals/{asked['approval']}", "dana", {"approve": True})
    assert done["deleted"] == 1 and _held(notes) == {"note-001.md"}
    gone = _mcp(
        notes, "dana", "remove_source", {"knowledge_base": "temp", "source_name": "temp~scratch"}
    )
    assert gone.get("status") == "waiting_for_approval", gone
    assert "scratch" in gone["title"]
    assert "error" in _mcp(notes, "eve", "archive_documents", given)


def test_a_script_of_your_own_deletes_as_before(notes):
    _fill(notes, 2)
    body = {"documents": ["note-000.md"], "source_name": "temp~scratch"}
    headers = {**notes["token"], "X-Pheasant-Knowledge-Base": "temp"}
    reply = notes["client"].post("/documents/archive", json=body, headers=headers)
    assert reply.status_code == 200 and "approval" not in reply.json()
    assert _held(notes) == {"note-001.md"}


def test_an_approval_lapses_after_a_day(notes):
    _fill(notes, 1)
    card = _delete_all(notes)
    with workspace_scope.system():
        notes["state"].execute(
            "UPDATE agent_approvals SET expires_at='2020-01-01T00:00:00+00:00' WHERE id=?",
            (card["approval"],),
        )
    path = f"/approvals/{card['approval']}"
    assert _call(notes, "GET", path, "dana")["state"] == store.LAPSED
    assert _call(notes, "POST", path, "dana", {"approve": True}, 409)["code"] == (
        "APPROVAL_SETTLED"
    )
    assert len(_held(notes)) == 1


def test_a_source_comes_back_whole(notes):
    _fill(notes, 2)
    remove = {"kind": "do", "steps": [{"do": "remove_source", "source": "scratch", "kb": "temp"}]}
    done = _press(notes, _card(_say(notes, "@agent remove scratch", remove)))
    assert done["deleted"] == 1 and _held(notes) == set()
    [held] = _call(notes, "GET", "/held", "dana")["held"]
    _call(notes, "POST", f"/held/{held['id']}/restore", "op", {}, 404)
    _call(notes, "POST", f"/held/{held['id']}/restore", "eve", {}, 403)
    _call(notes, "POST", f"/held/{held['id']}/restore", "dana", {})
    _sync(notes)
    assert len(_held(notes)) == 2


def test_id_1_an_approval_opens_from_inside_and_outside_a_knowledge_base(notes, monkeypatch):
    from pheasant.persistence import workspace_scope

    held = {"at": workspace_scope.OPERATOR}
    monkeypatch.setattr(workspace_scope, "accountable_workspace", lambda: held["at"])
    home = workspace_scope.REGION.default_workspace
    assert home

    def seen(where: str) -> set[str]:
        held["at"] = where
        return {one["id"] for one in _call(notes, "GET", "/approvals", "dana")["approvals"]}

    for asked_at in (home, workspace_scope.OPERATOR):
        _fill(notes, 1)
        held["at"] = asked_at
        given = {"knowledge_base": "temp", "documents": ["note-000.md"]}
        told = _mcp(notes, "dana", "archive_documents", given)
        assert "approval" in told, (asked_at, told)
        asked = told["approval"]
        assert asked in seen(workspace_scope.OPERATOR) and asked in seen(home)
        assert asked not in seen("another-company")
        held["at"] = workspace_scope.OPERATOR
        assert _call(notes, "GET", f"/approvals/{asked}", "dana")["id"] == asked
        held["at"] = "another-company"
        _call(notes, "GET", f"/approvals/{asked}", "dana", status=404)
        held["at"] = home
        _call(notes, "POST", f"/approvals/{asked}", "dana", {"approve": False})


def test_a_script_asks_first_once_an_admin_says_so(notes):
    _fill(notes, 2)
    rule = "agents.keys_delete_at_once"
    workers.by_hand(False)
    workers.require_names(True)
    _call(notes, "PUT", "/admin/settings", "op", {"name": rule, "value": False})
    headers = {**notes["token"], "X-Pheasant-Knowledge-Base": "temp"}
    client = notes["client"]
    try:
        body = {"documents": ["note-000.md"], "source_name": "temp~scratch"}
        asked = client.post("/documents/archive", json=body, headers=headers).json()
        assert asked["status"] == "waiting_for_approval" and len(_held(notes)) == 2
        saved = client.post(
            "/artifacts", json={"title": "Kept", "markdown": "Some words."}, headers=headers
        )
        assert saved.status_code == 200, saved.text
        mine = saved.json()["id"]
        many = {"ids": [mine], "dry_run": False}
        asked = client.post("/artifacts/delete", json=many, headers=headers).json()
        assert asked["status"] == "waiting_for_approval", asked
        assert client.get(f"/artifacts/{mine}", headers=headers).status_code == 200
        gone = client.post(
            "/knowledge-bases/temp/remove-now", json={"confirm": "temp"}, headers=headers
        )
        assert gone.status_code == 403 and gone.json()["code"] == "PERSON_NEEDED"
    finally:
        _call(notes, "PUT", "/admin/settings", "op", {"name": rule, "value": None})
        workers.by_hand(True)


def test_health_brings_back_the_document_with_its_file(notes, monkeypatch):
    from pheasant.services import upkeep
    from pheasant.upkeep import items

    _fill(notes, 2)
    _press(notes, _delete_all(notes, documents=["note-000.md"]))
    before = _call(notes, "GET", "/held", "dana")["held"]
    held = before[0]
    state, path = notes["state"], notes["folder"] / "note-000.md"
    with workspace_scope.system(), workspace_scope.pool():
        item = items.set_aside(
            state,
            root=notes["folder"],
            path=path,
            label="note-000.md",
            kb_id="temp",
            until=held["until"],
            actor="dana",
        )
    store.with_file(state, held["id"], item)
    assert not path.exists()

    def answered(context: Any, action: str, data: dict[str, Any]) -> dict[str, Any]:
        with workspace_scope.system(), workspace_scope.pool():
            return {"state": items.restore(context.state, data["id"], "op")["state"]}

    monkeypatch.setattr(upkeep, "_ask", answered)
    _call(notes, "POST", f"/region/upkeep/holds/{item}/restore", "op", {})
    assert path.exists() and len(_call(notes, "GET", "/held", "dana")["held"]) == len(before) - 1
    _sync(notes)
    assert "note-000.md" in _held(notes)


def _leaving(region: dict[str, Any], *names: str) -> None:
    for name in names:
        made = {"name": name, "visibility": "everyone"}
        _call(region, "POST", "/knowledge-bases", "dana", made)
        card = _card(_say(region, f"@agent remove the knowledge base {name}"))
        assert "14 days" in " ".join(str(row["value"]) for row in card["rows"])
        done = _call(region, "POST", f"/approvals/{card['approval']}", "dana", {"approve": True})
        assert done["deleted"] == 1 and _state(region, name) == "purge_scheduled"


def _state(region: dict[str, Any], name: str) -> str:
    kb_id = name.lower().replace(" ", "-")
    with workspace_scope.system():
        [row] = region["state"].rows(
            "SELECT status FROM knowledge_base_lifecycle WHERE kb_id=?", (kb_id,)
        )
    return str(row["status"])


def _bases_card(region: dict[str, Any], **picked: Any) -> dict[str, Any]:
    step = {"do": MANY, "what": "knowledge_bases", **picked}
    ask = "@agent remove all KBs that are (being removed)"
    return _card(_say(region, ask, {"kind": "do", "steps": [step]}, who="op"))


def test_knowledge_bases_already_being_removed_are_deleted_for_good_when_asked_again(notes):
    _leaving(notes, "Old one", "Old two")
    assert _state(notes, "Old one") == _state(notes, "Old two") == "purge_scheduled"
    card = _bases_card(notes, contains="(being removed)")
    assert card["title"] == "Delete 2 knowledge bases for good"
    assert "cannot be undone" in card["warnings"][0]
    assert not any("14 days" in str(row["value"]) for row in card["rows"])
    done = _call(notes, "POST", f"/approvals/{card['approval']}", "op", {"approve": True})
    assert done["deleted"] == 2 and done["left_out"] == 0 and not done["can_undo"]
    assert "2 knowledge bases are deleted for good" in done["says"]
    assert _state(notes, "Old one") == _state(notes, "Old two") == "purged"
    assert _call(notes, "GET", "/held", "dana")["held"] == []
    shown = json.dumps(_call(notes, "GET", "/knowledge-bases", "dana"))
    assert "old-one" not in shown and "old-two" not in shown


def test_one_already_being_removed_is_deleted_for_good_by_its_shown_name(notes):
    _leaving(notes, "Old three")
    ask = "@agent remove the knowledge base Old three (being removed)"
    assert "needs the Admin role" in _say(notes, ask)["text"]
    assert _state(notes, "Old three") == "purge_scheduled"
    card = _card(_say(notes, ask, who="op"))
    assert card["title"] == "Delete Old three for good"
    done = _call(notes, "POST", f"/approvals/{card['approval']}", "op", {"approve": True})
    assert done["deleted"] == 1 and _state(notes, "Old three") == "purged"


def test_one_restored_after_the_final_card_is_left_alone(notes):
    _leaving(notes, "Old four")
    card = _bases_card(notes, names=["Old four"])
    _call(notes, "POST", "/knowledge-bases/old-four/restore", "dana")
    done = _call(notes, "POST", f"/approvals/{card['approval']}", "op", {"approve": True})
    assert done["deleted"] == 0 and done["left_out"] == 1
    assert _state(notes, "Old four") == "active"


def test_a_mixed_ask_never_skips_the_wait_for_one_still_in_use(notes):
    _leaving(notes, "Old five")
    made = {"name": "Old six", "visibility": "everyone"}
    _call(notes, "POST", "/knowledge-bases", "dana", made)
    card = _bases_card(notes, names=["Old five", "Old six"])
    assert card["title"] == "Delete 1 knowledge base"
    done = _call(notes, "POST", f"/approvals/{card['approval']}", "op", {"approve": True})
    assert done["deleted"] == 1 and done["can_undo"]
    assert _state(notes, "Old five") == _state(notes, "Old six") == "purge_scheduled"
