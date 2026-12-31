# ruff: noqa: F811
from __future__ import annotations

import json
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.persistence import workspace_scope
from pheasant.security import workers
from pheasant.services import agent_actions, agent_wiki, kb_scope
from tests.test_agent_approvals import _mcp, _sync, notes  # noqa: F401
from tests.test_agent_sessions import (  # noqa: F401
    _call,
    _card,
    _press,
    _say,
    region,
    shared,
)
from tests.test_living_wiki import (  # noqa: F401
    KB,
    _built,
    _changed,
    _index,
    _page,
    _switch,
    _texts,
    _tick,
    _write,
    desk,
)

pytestmark = pytest.mark.module_database
NAME = "Harbor Ledger"


def _do(desk: dict[str, Any], do: str, who: str = "dana", **values: Any) -> dict[str, Any]:
    plan = {"kind": "do", "steps": [{"do": do, "kb": KB, **values}]}
    return _say(desk, f"@agent {do} please", plan, who=who)


def _undo(desk: dict[str, Any], done: dict[str, Any], session: str, who: str = "dana") -> Any:
    path = f"/agent/steps/{done['step']}/undo"
    return _call(desk, "POST", path, who)


def test_the_agent_says_what_the_wiki_holds_and_which_pages_wait(desk):
    _built(desk)
    look = {"kind": "look", "look": [{"get": "wiki", "page": NAME, "kb": KB}]}
    reply = _say(desk, "What does the wiki say about Harbor Ledger?", look, {"answer": "Seen."})
    assert "Seen." in json.dumps(reply)
    asked = json.dumps(desk["model"].asked)
    assert "Lisbon" in asked and "ledger-3.md" in asked
    with workspace_scope.system(), workspace_scope.pool(), workers.act_as(workers.SYNCS):
        with kb_scope.bound_owner(desk["context"].state, KB):
            told = agent_wiki.look(desk["context"], {"contains": "harbor"})
    assert told["total"] == 1 and told["pages"][0]["title"] == NAME


def test_every_wiki_action_says_its_right_level_undo_and_example():
    known = agent_actions.every()
    for one in agent_wiki.ACTIONS:
        told = known[one.name]
        assert told.area == "Wiki" and told.right in ("artifacts.manage", "security.manage")
        assert told.example and 3 <= told.level <= 5, one.name
    assert known["wiki.remove"].level == 5 and known["wiki.build"].level == 4


def test_an_edit_asked_for_in_words_is_shown_done_and_taken_back(desk):
    _built(desk)
    old, new = "Harbor Ledger keeps ten years of invoices.", "Harbor Ledger can fly."
    card = _card(_do(desk, "wiki.edit", page=NAME, old=old, new=new))
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows == {"Now": old, "New": new} and card["level"] == 3
    assert old in _texts(_page(desk))
    done = _press(desk, card)
    assert "don't fully back" in done["says"] and new in _texts(_page(desk))
    _undo(desk, done, card["session"])
    assert old in _texts(_page(desk)) and new not in _texts(_page(desk))


def test_a_reader_and_a_steward_are_refused_what_is_not_theirs(desk):
    _built(desk)
    said = json.dumps(_do(desk, "wiki.pause"))
    assert "That needs the Admin role here." in said and '"code"' not in said
    said = json.dumps(_do(desk, "wiki.publish", who="eve", page=NAME))
    assert "That needs the Contributor role here." in said
    assert "action" not in {part["type"] for part in json.loads(said)["parts"]}
    assert _index(desk)["wiki"]["state"] != "paused"


def test_deleting_a_page_waits_for_a_person_and_comes_back(desk):
    _built(desk)
    card = _card(_do(desk, "wiki.remove", who="op", pages=[NAME]))
    assert card["danger"] and card["level"] == 5 and card["approval"]
    assert [item["address"] for item in card["items"]] == [NAME]
    key = desk["client"].post("/auth/keys", json={"name": "script", "days": 1}, headers=desk["op"])
    desk["key"] = {"Authorization": f"Bearer {key.json()['key']}"}
    workers.require_names(True)
    workers.by_hand(False)
    try:
        assert _press(desk, card, "key", 403)["code"] == "PERSON_NEEDED"
        gone = {"action": "remove", "page": "harbor-ledger"}
        told = _mcp(desk, "op", "manage_wiki", {**gone, "knowledge_base": KB})
        assert told.get("status") == "waiting_for_approval", told
        assert "/agent" in told["link"]
        body = {"pages": ["harbor-ledger"]}
        asked = _call(desk, "POST", f"/kb/{KB}/wiki/remove", "key", body)
        assert asked["status"] == "waiting_for_approval"
        assert _index(desk)["pages"]
    finally:
        workers.require_names(False)
        workers.by_hand(True)
    done = _press(desk, card, "op")
    assert _index(desk)["pages"] == []
    _undo(desk, done, card["session"], "op")
    assert [page["slug"] for page in _index(desk)["pages"]] == ["harbor-ledger"]


def test_run_1_pausing_stops_the_writer_and_resuming_catches_up(desk):
    _built(desk)
    _call(desk, "POST", f"/kb/{KB}/wiki/pause", "dana", {"paused": True}, 403)
    _call(desk, "POST", f"/kb/{KB}/wiki/pause", "op", {"paused": True})
    calls = len(desk["writer"].calls)
    _write(desk, "ledger-4.md", "Harbor Ledger keeps twelve years of invoices.")
    _sync(desk)
    _changed(desk)
    assert _tick(desk) == 0 and len(desk["writer"].calls) == calls
    assert _index(desk)["wiki"]["state"] == "paused"
    _call(desk, "POST", f"/kb/{KB}/wiki/pause", "op", {"paused": False})
    _tick(desk)
    assert any("twelve" in text for text in _texts(_page(desk)))


def test_ui_2_a_watched_page_tells_its_watcher_when_it_changes(desk):
    _built(desk)
    page = _page(desk)
    headers = {"X-Pheasant-Knowledge-Base": KB}
    desk["watcher"] = {**desk["dana"], **headers}
    _call(desk, "POST", f"/artifacts/{page['id']}/watch", "watcher", {})
    [mine] = _call(desk, "GET", "/watches", "watcher")["watches"]
    assert mine["page"] == "harbor-ledger" and mine["kind"] == "wiki" and not mine["unread"]
    _write(desk, "ledger-4.md", "Harbor Ledger keeps twelve years of invoices.")
    _sync(desk)
    _built(desk)
    [mine] = _call(desk, "GET", "/watches", "watcher")["watches"]
    assert mine["unread"]
    _switch(desk, False)
    assert _call(desk, "GET", "/watches", "watcher")["watches"] == []
    _switch(desk, True)
    _call(desk, "DELETE", f"/watches/{page['id']}", "watcher")


def _found(desk: dict[str, Any], who: str = "dana") -> list[dict[str, Any]]:
    given = {"query": "Harbor Ledger invoices", "knowledge_base": KB, "max_results": 20}
    told = _mcp(desk, who, "search_context", given)
    return [hit for hit in told["results"] if "wiki/" in str(hit.get("relative_path"))]


def test_mcp_2_a_wiki_page_in_a_search_says_so_and_goes_when_the_wiki_is_off(desk):
    _built(desk)
    with workspace_scope.system(), workspace_scope.pool(), workers.act_as(workers.SYNCS):
        desk["tools"].engine.sync_source("temp~artifacts", "incremental")
    hits = _found(desk)
    assert hits, "the wiki page is not searchable"
    assert hits[0]["wiki"]["slug"] == "harbor-ledger"
    assert {one["path"] for one in hits[0]["wiki"]["citations"]} <= {
        f"ledger-{n}.md" for n in range(1, 5)
    }
    _switch(desk, False)
    assert _found(desk) == []


def test_ui_2_at_wiki_answers_from_its_pages_alone_and_says_when_it_is_off(desk):
    from pheasant.services import scope

    _built(desk)
    context = desk["context"]
    with workspace_scope.system(), workspace_scope.pool(), workers.act_as(workers.SYNCS):
        with kb_scope.bound_owner(context.state, KB):
            names = "current_document current_directory source_name path_prefix exclude_documents"
            asked = {"keyword": "wiki", **dict.fromkeys(names.split())}
            found = scope.resolve_keywords(context, **asked)
            assert found.source_name == "temp~artifacts" and found.path_prefix == "wiki"
            _switch(desk, False)
            told = scope.resolve_keywords(context, **asked)
    assert told.missing == "@wiki" and "Admin" in " ".join(told.notes)


def test_run_2_a_private_wiki_is_its_owners_alone(desk):
    from tests.test_private_visibility import KB as PRIVATE

    path = f"/kb/{PRIVATE}/wiki"
    mine = _call(desk, "GET", path, "dana")
    assert mine["knowledge_base"] == PRIVATE
    for who in ("op", "eve"):
        reply = desk["client"].get(path, headers=desk[who])
        assert reply.status_code in (403, 404) and "pages" not in reply.json()
        told = _mcp(desk, who, "list_wiki_pages", {"knowledge_base": PRIVATE})
        assert told.get("error"), [
            (c.get("source_id"), c.get("node_id"), c.get("type"), c.get("relative_path"))
            for c in told["citations"]
        ]
    desk["inside"] = {**desk["op"], "X-Pheasant-Knowledge-Base": PRIVATE}
    body = {"name": "wiki.enabled", "value": False}
    reply = desk["client"].put("/admin/settings", json=body, headers=desk["inside"])
    assert reply.status_code in (403, 404), reply.text


def test_gtm_3_and_ext_1_a_tracked_company_keeps_its_own_page(desk, monkeypatch):
    from pheasant import extensions
    from pheasant.services import wiki_plan

    seeds = [{"id": "company:harbor", "label": "Harbor Ledger", "names": ["Harbor"]}]
    tracker = extensions.Extension(id="gtm", api_version=1, entity_seeds=lambda *_a: seeds)
    monkeypatch.setattr(extensions, "installed_extensions", lambda: (tracker,))
    _changed(desk)
    _tick(desk)
    assert _index(desk)["pages"] == [] and "page" not in desk["writer"].calls
    with workspace_scope.system(), workspace_scope.pool(), workers.act_as(workers.SYNCS):
        with kb_scope.bound_owner(desk["context"].state, KB):
            found = wiki_plan.subjects(desk["context"], 1, {})
    assert "Harbor Ledger" not in {one.title for one in found}


def test_cost_1_the_first_build_has_its_dollar_once_and_upkeep_has_the_month(desk):
    from pheasant.telemetry import run_scope

    real, buckets = desk["writer"].complete, []

    def complete(*given: Any, **more: Any) -> str:
        [bucket] = run_scope.current().buckets
        buckets.append((bucket.key.split(":")[1], bucket.limit_micros))
        return real(*given, **more)

    desk["writer"].complete = complete
    _built(desk)
    assert set(buckets) == {("first", 1_000_000)}
    buckets.clear()
    _switch(desk, False)
    _tick(desk)
    _switch(desk, True)
    _write(desk, "ledger-4.md", "Harbor Ledger keeps twelve years of invoices.")
    _sync(desk)
    _changed(desk)
    _tick(desk)
    assert buckets and set(buckets) == {("month", 10_000_000)}


def test_perf_1_the_measures_say_what_is_backed_how_soon_and_what_it_cost(desk):
    _built(desk)
    path = f"/kb/{KB}/wiki/measures"
    told = _call(desk, "GET", path, "dana")
    assert told["backed_share"] == 1.0 and told["sentences"] == 4 and told["updates"] == 1
    assert told["update_seconds_p95"] < 60 and told["monthly_limit"] == 10
    _call(desk, "GET", path, "eve", None, 403)
    _call(desk, "GET", path, None, None, 401)
    given = {"action": "measures", "knowledge_base": KB}
    assert _mcp(desk, "dana", "manage_wiki", given) == told


@pytest.fixture
def outside(desk: dict[str, Any]) -> Any:
    rules = desk["context"].config.agents
    a2a = desk["client"].app.state.services.config.server.a2a
    before = (rules.own_agent_addresses, a2a.enabled)
    rules.own_agent_addresses, a2a.enabled = True, True
    yield desk
    _call(desk, "DELETE", f"/agents/publication?knowledge_base={KB}", "op")
    rules.own_agent_addresses, a2a.enabled = before


def _card_skills(desk: dict[str, Any]) -> set[str]:
    card = _call(desk, "GET", f"/a2a/{KB}/.well-known/agent-card.json", "dana")
    return {skill["id"] for skill in card["skills"]}


def test_ext_1_a_published_agent_lists_and_reads_the_wiki_until_it_is_off(outside):
    from tests.test_agent_runs_api import _send

    _built(outside)
    _call(outside, "PUT", f"/agents/publication?knowledge_base={KB}", "op", {})
    assert "wiki" in _card_skills(outside)
    listed = _send(outside, f"/a2a/{KB}", "dana", "pages", metadata={"skillId": "wiki"}).json()
    assert "harbor-ledger" in json.dumps(listed["task"]["artifacts"])
    page = {"skillId": "wiki", "page": "harbor-ledger"}
    read = _send(outside, f"/a2a/{KB}", "dana", "read it", metadata=page).json()
    assert "Lisbon" in json.dumps(read["task"]["artifacts"])
    assert "ledger-3.md" in json.dumps(read["task"]["artifacts"])
    assert _send(outside, f"/a2a/{KB}", "nobody", "read it", metadata=page).status_code == 401
    _switch(outside, False)
    assert "wiki" not in _card_skills(outside)
    closed = _send(outside, f"/a2a/{KB}", "dana", "read it", metadata=page).json()
    assert closed["task"]["status"]["state"] == "TASK_STATE_REJECTED"
    assert "Lisbon" not in json.dumps(closed)


def test_api_2_a_page_is_changed_through_ones_own_agent_over_a2a(outside):
    from tests.test_agent_runs_api import _send

    _built(outside)
    page = _page(outside)
    held = _call(outside, "PUT", "/agent/address", "dana", {"enabled": True})
    step = {"do": "wiki.pin", "kb": KB, "page": NAME}
    outside["model"].replies = [{"kind": "do", "steps": [step]}]
    said = f"@agent pin the {NAME} page"
    assert _send(outside, held["address"], "eve", said).status_code == 404
    assert _send(outside, held["address"], "nobody", said).status_code == 401
    status = _send(outside, held["address"], "dana", said).json()["task"]["status"]
    assert status["state"] in ("TASK_STATE_INPUT_REQUIRED", "TASK_STATE_COMPLETED"), status
    assert _page(outside)["revision"] == page["revision"]
    _call(outside, "PUT", "/agent/address", "dana", {"enabled": False})


def test_ui_2_at_wiki_cites_nothing_but_pages(desk):
    _built(desk)
    with workspace_scope.system(), workspace_scope.pool(), workers.act_as(workers.SYNCS):
        desk["tools"].engine.sync_source("temp~artifacts", "incremental")
    asked = {"question": "@wiki who owns Harbor Ledger?"}
    told = _call(desk, "POST", f"/k/{KB}/assistant/chat", "dana", asked)
    paths = {str(c.get("relative_path") or c.get("path")) for c in told["citations"]}
    assert paths and all(path.startswith("wiki/") for path in paths), paths


def test_off_1_an_export_of_the_tables_leaves_out_pages_nobody_is_shown(desk):
    from pheasant import analytics

    _built(desk)

    def exported() -> list[Any]:
        with workspace_scope.system(), workspace_scope.pool():
            columns = [("id", "TEXT"), ("kind", "TEXT")]
            pages = analytics._stream_table(desk["state"], "saved_artifacts", columns, 1)
            return [row for page in pages for row in page if row[1] == "wiki"]

    assert len(exported()) == 1
    _switch(desk, False)
    _tick(desk)
    assert exported() == []


def test_safe_1_undoing_a_rewrite_brings_back_what_it_cited(desk):
    from pheasant.services import wiki_store

    source = {"index": 1, "source": "s", "path": "a.md", "status": "current"}
    unit = {"id": "u1", "text": "Old.", "citations": [1], "origin": "source", "state": "backed"}
    held = {"blocks": [{"type": "paragraph", "sentences": [unit]}], "id": "s1", "heading": "One"}
    before = {"title": "T", "sections": [held], "sources": [source], "revision": 1}
    payload: dict[str, Any] = {}
    wiki_store.draft_store._remember(payload, before, "rewrite", cited=before["sources"])
    after = {"title": "T", "sections": [], "sources": [], "revision": 2}
    assert wiki_store.step_back(after, payload) == "rewrite"
    assert [one["index"] for one in after["sources"]] == [1] and "cited" not in after
    [(_section, back)] = list(wiki_store.doc.sentences(after))
    assert back["text"] == "Old." and back["stale"] is True


def test_artifacts_lists_the_wikis_pages_and_finds_them(desk):
    before = _call(desk, "GET", f"/k/{KB}/artifacts", "dana")
    assert "wiki" not in before
    _built(desk)
    told = _call(desk, "GET", f"/k/{KB}/artifacts", "dana")
    assert told["wiki"]["total"] == 1
    [page] = told["wiki"]["pages"]
    assert page["slug"] == "harbor-ledger" and page["title"] == NAME
    assert not any(item["kind"] == "wiki" for item in told["artifacts"])
    for q, found in (("harbor", 1), ("har*ger", 1), ("wiki", 1), ("nothing like it", 0)):
        asked = _call(desk, "GET", f"/k/{KB}/artifacts?q={q}", "dana")
        assert asked.get("wiki", {}).get("total", 0) == found, q
    assert _call(desk, "GET", f"/k/{KB}/artifacts?kind=wiki", "dana")["wiki"] == told["wiki"]
    for narrowed in ("archived=true", "owner=dana", "conversation_id=c", "kind=report"):
        assert "wiki" not in _call(desk, "GET", f"/k/{KB}/artifacts?{narrowed}", "dana"), narrowed
    assert _mcp(desk, "dana", "list_artifacts", {"knowledge_base": KB})["wiki"] == told["wiki"]
    _switch(desk, False)
    assert "wiki" not in _call(desk, "GET", f"/k/{KB}/artifacts", "dana")


def test_artifacts_hides_what_a_reader_may_not_open_from_the_wiki(desk, monkeypatch):
    monkeypatch.setattr(desk["context"].config.security, "acl_enforced", True)
    _built(desk)
    acl = json.dumps({"public": False, "principals": ["someone-else"]})
    with workspace_scope.system():
        desk["state"].execute(
            "UPDATE artifacts SET acl=? WHERE relative_path='ledger-3.md'", (acl,)
        )
    [page] = _call(desk, "GET", f"/k/{KB}/artifacts", "dana")["wiki"]["pages"]
    assert page["summary"] == ""
    with workspace_scope.system():
        desk["state"].execute(
            "UPDATE artifacts SET acl=? WHERE relative_path LIKE 'ledger-%'", (acl,)
        )
    assert "wiki" not in _call(desk, "GET", f"/k/{KB}/artifacts", "dana")
