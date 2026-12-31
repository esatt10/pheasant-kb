# ruff: noqa: F811
from __future__ import annotations

import io
import json
import re
import shutil
import zipfile
from collections.abc import Iterator
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.config.wiki import WikiSettings
from pheasant.persistence import wiki_tables as tables
from pheasant.persistence import workspace_scope
from pheasant.security import workers
from pheasant.security.authorization import PermissionDenied
from pheasant.services import draft_checks, kb_scope, wiki, wiki_identity, wiki_plan, wiki_upkeep
from pheasant.services.wiki_plan import Place, Subject
from tests.test_agent_approvals import _mcp, _sync, notes  # noqa: F401
from tests.test_agent_sessions import _call, region, shared  # noqa: F401

pytestmark = pytest.mark.module_database
KB = "temp"
FACTS = {
    "ledger-1.md": "Harbor Ledger records every invoice of the company.",
    "ledger-2.md": "Harbor Ledger closes its books on the fifth day of each month.",
    "ledger-3.md": "Harbor Ledger is owned by the finance team in Lisbon.",
    "ledger-4.md": "Harbor Ledger keeps ten years of invoices.",
}


class Writer:
    model_id = "wiki-model"
    provider = "openai"
    base_url = None
    last_failure = None

    def __init__(self) -> None:
        self.calls: list[str] = []

    def complete(self, system: str, prompt: str, **_more: Any) -> str:
        self.calls.append("section" if "rewrite one section" in system else "page")
        lines = [] if "rewrite one section" in system else ["## What it is"]
        for index, body in re.findall(r"\n\[(\d+)\] [^\n]+\n(.*?)(?=\n\n\[|\Z)", prompt, re.S):
            for sentence in re.findall(r"Harbor Ledger [^.\n]+\.", body):
                line = f"- {sentence} [{index}]"
                if line.split(" [")[0] not in " ".join(lines):
                    lines.append(line)
        return "\n".join(lines)

    def try_complete(self, _system: str, prompt: str, **_more: Any) -> str:
        self.calls.append("check")
        said = []
        for key, text in re.findall(r'<sentence id="([^"]+)">(.*?)</sentence>', prompt):
            body = re.search(
                rf'<passage sentence="{key}" n="(\d+)">\n(.*?)</passage>', prompt, re.S
            )
            held = body is not None and text.strip(" .") in body.group(2)
            said.append(
                {
                    "id": key,
                    "claims": [
                        {
                            "claim": text,
                            "verdict": "supported" if held else "unsupported",
                            "passage": int(body.group(1)) if body else None,
                            "quote": text if held else "",
                        }
                    ],
                }
            )
        return json.dumps({"sentences": said})


@pytest.fixture
def desk(notes: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    writer = Writer()
    monkeypatch.setattr(draft_checks, "writer_model", lambda *_a, **_k: writer)
    context = notes["tools"].services
    desk = {**notes, "writer": writer, "context": context}
    _switch(desk, True)
    for name, fact in FACTS.items():
        _write(desk, name, fact)
    with workspace_scope.pool(), workspace_scope.system(), workers.act_as(workers.SYNCS):
        notes["tools"].register_source(
            KB, "scratch", "markdown_folder", path=str(notes["folder"]), include=["**/*.md"]
        )
    _sync(desk)
    yield desk
    _switch(desk, None)
    with workspace_scope.system():
        for table in ("wiki_pages", "wiki_work", "archived_documents"):
            notes["state"].execute(f"DELETE FROM {table}")
        notes["state"].execute("DELETE FROM saved_artifacts WHERE kind='wiki'")


def _write(desk: dict[str, Any], name: str, text: str) -> None:
    (desk["folder"] / name).write_text(f"# {name}\n\n{text}\n", encoding="utf-8")


def _switch(desk: dict[str, Any], on: bool | None, status: int = 200) -> dict[str, Any]:
    body = {"name": "wiki.enabled", "value": on}
    return _call(desk, "PUT", "/admin/settings", "op", body, status)


def _changed(desk: dict[str, Any]) -> None:
    with workspace_scope.pool(), workspace_scope.system(), workers.act_as(wiki_identity.WRITER):
        context = desk["context"]
        with kb_scope.bound_owner(context.state, KB):
            tables.note_changes(context.state, KB, wiki_upkeep.source_of(context), {"temp~scratch"})


def _tick(desk: dict[str, Any]) -> int:
    with workspace_scope.pool(), workspace_scope.system(), workers.act_as(wiki_identity.WRITER):
        worker = wiki_upkeep.Worker(desk["context"])
        worker._looked = 1e12
        return worker.tick()


def _built(desk: dict[str, Any]) -> dict[str, Any]:
    _changed(desk)
    assert _tick(desk) >= 1
    return _index(desk)


def _index(desk: dict[str, Any], who: str = "dana", q: str = "") -> dict[str, Any]:
    return _call(desk, "GET", f"/kb/{KB}/wiki?q={q}", who)


def _page(desk: dict[str, Any], slug: str = "harbor-ledger", who: str = "dana") -> dict[str, Any]:
    return _call(desk, "GET", f"/kb/{KB}/wiki/{slug}", who)


def _texts(page: dict[str, Any]) -> list[str]:
    return [u["text"] for s in page["sections"] for b in s["blocks"] for u in b["sentences"]]


def test_api_1_a_page_is_written_with_a_citation_on_every_sentence(desk):
    told = _built(desk)
    assert [page["slug"] for page in told["pages"]] == ["harbor-ledger"], told
    page = _page(desk)
    assert len(_texts(page)) == 4 and page["written_by"] == "Wiki writer"
    for section in page["sections"]:
        for block in section["blocks"]:
            for unit in block["sentences"]:
                assert unit["citations"] and unit["state"] == "backed"
    assert {source["path"] for source in page["sources"]} == set(FACTS)
    assert page["log"][0]["did"] == "written" and page["withheld"] == 0
    assert _index(desk, q="nothing-like-it")["pages"] == []


def test_api_2_a_build_says_its_cost_first_and_only_an_admin_starts_one(desk, monkeypatch):
    from pheasant.telemetry import spend

    monkeypatch.setattr(spend.GUARD, "price_of", lambda *_a: (1.0, 0.1, 6.0))
    told = _call(desk, "POST", f"/kb/{KB}/wiki/compile", "op", {})
    assert told["status"] == "estimate" and told["pages"] == 1 and 0 < told["cost"] < 1
    assert desk["writer"].calls == [] and _index(desk)["pages"] == []
    refused = _call(desk, "POST", f"/kb/{KB}/wiki/compile", "dana", {"limit": 1}, 403)
    assert "security.manage" in str(refused)
    _call(desk, "POST", f"/kb/{KB}/wiki/compile", None, {"limit": 1}, 401)
    asked = _call(desk, "POST", f"/kb/{KB}/wiki/compile", "op", {"limit": 1})
    assert asked["status"] == "queued"
    _tick(desk)
    assert _index(desk)["wiki"]["pages"] == 1


def test_api_2_an_edit_is_checked_like_any_sentence_and_can_be_taken_back(desk):
    _built(desk)
    page = _page(desk)
    unit = page["sections"][0]["blocks"][0]["sentences"][0]
    path = f"/kb/{KB}/wiki/harbor-ledger"
    change = {"sentence": unit["id"], "text": "Harbor Ledger can fly.", "revision": 1}
    _call(desk, "PATCH", path, "eve", change, 403)
    _call(desk, "PATCH", path, None, change, 401)
    _call(desk, "PATCH", path, "dana", {**change, "revision": 99}, 409)
    after = _call(desk, "PATCH", path, "dana", {**change, "revision": page["revision"]})
    [edited] = [
        u
        for s in after["sections"]
        for b in s["blocks"]
        for u in b["sentences"]
        if u["id"] == unit["id"]
    ]
    assert edited["text"] == "Harbor Ledger can fly." and edited["state"] == "not_backed"
    assert edited["edited"] and after["can_undo"]
    _call(desk, "PATCH", path, "dana", {"undo": True})
    assert unit["text"] in _texts(_page(desk))


def test_api_3_the_export_is_a_bundle_pheasant_reads_as_explicit(desk):
    _built(desk)
    client = desk["client"]
    reply = client.get(f"/kb/{KB}/wiki/export", headers=desk["dana"])
    assert reply.status_code == 200 and reply.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(reply.content)) as held:
        files = {name: held.read(name).decode("utf-8") for name in held.namelist()}
    assert {"index.md", "log.md", "wiki.yaml"} < set(files)
    [page] = [text for name, text in files.items() if name.endswith("harbor-ledger.md")]
    for word in ("sources:", "generated:", "stale_after:", "okf_version"):
        assert word in page + files["index.md"], word
    for name, text in files.items():
        (desk["folder"] / "bundle" / name).parent.mkdir(parents=True, exist_ok=True)
        (desk["folder"] / "bundle" / name).write_text(text, encoding="utf-8")
    _sync(desk)
    with workspace_scope.system():
        [bundle] = desk["state"].rows("SELECT attrs FROM graph_nodes WHERE type='okf_bundle'")
    shutil.rmtree(desk["folder"] / "bundle")
    assert "explicit" in str(bundle["attrs"])
    again = client.get(f"/kb/{KB}/wiki/export", headers=desk["dana"])
    assert again.content == reply.content
    mine = _mcp(desk, "dana", "manage_wiki", {"action": "export", "knowledge_base": KB})
    assert sorted(mine["files"]) == sorted(files)


def test_mcp_1_pages_are_listed_and_read_on_each_address(desk):
    _built(desk)
    listed = _mcp(desk, "dana", "list_wiki_pages", {"knowledge_base": KB})
    assert [one["slug"] for one in listed["pages"]] == ["harbor-ledger"]
    read = _mcp(desk, "dana", "read_wiki_page", {"page": "harbor-ledger", "knowledge_base": KB})
    assert _texts(read) == _texts(_page(desk))
    lost = _mcp(desk, "dana", "read_wiki_page", {"page": "nothing", "knowledge_base": KB})
    missing = _call(desk, "GET", f"/kb/{KB}/wiki/nothing", "dana", None, 404)
    assert lost["error"].endswith(missing["detail"])
    nobody = {**desk, "nobody": {}}["client"].post("/mcp/", json={"jsonrpc": "2.0"})
    assert nobody.status_code == 401


def test_mcp_1_explaining_a_node_brings_its_page_with_citations(desk):
    _built(desk)
    with workspace_scope.system():
        rows = desk["state"].rows(
            "SELECT node_id FROM graph_nodes WHERE label='Harbor Ledger' AND type='entity'"
        )
    told = _call(desk, "GET", f"/k/{KB}/nodes/explain?node_id={rows[0]['node_id']}", "dana")
    assert told["wiki"]["slug"] == "harbor-ledger" and told["wiki"]["citations"]


def test_perf_1_only_what_cites_a_change_is_rewritten_and_nothing_else_costs_a_call(desk):
    _built(desk)
    desk["writer"].calls.clear()
    _write(desk, "lunch.md", "The canteen serves soup on Mondays.")
    _sync(desk)
    _built(desk)
    assert desk["writer"].calls == []
    _write(desk, "ledger-2.md", "Harbor Ledger closes its books on the ninth day of each month.")
    _sync(desk)
    _built(desk)
    page = _page(desk)
    assert any("ninth" in text for text in _texts(page))
    assert not any("fifth" in text for text in _texts(page))
    assert desk["writer"].calls.count("section") == 1 and "page" not in desk["writer"].calls
    last = page["log"][0]
    assert last["did"] == "rewritten" and any("fifth" in text for text in last["superseded"])
    assert last["sources"] == ["temp~scratch/ledger-2.md"]


def test_run_1_a_thousand_changes_are_one_run_and_a_rewrite_wakes_nothing(desk):
    class Change:
        changed_content = True
        source_id = "temp~scratch"

    class Own(Change):
        source_id = "temp~artifacts"

    context = desk["context"]
    with workspace_scope.pool(), workspace_scope.system(), workers.act_as(workers.WATCHES):
        wiki_upkeep.consume(context, [Change()] * 1000)
        assert _tick(desk) == 1 and _tick(desk) == 0
        assert wiki_upkeep.consume(context, [Own()] * 50) == 0
    assert _tick(desk) == 0


def test_run_2_the_writer_works_in_one_knowledge_base_with_fixed_rights(desk):
    context = desk["context"]
    writer = workers._KNOWN[wiki_identity.WRITER]
    assert writer.permissions == frozenset({"knowledge.use"})
    with workspace_scope.pool(), workspace_scope.system(), workers.act_as(wiki_identity.WRITER):
        with wiki_identity.writing_for(context, KB):
            wiki_identity.require_writer(context)
            with kb_scope.bound_owner(context.state, context.config.knowledge_base_id):
                with pytest.raises(PermissionDenied):
                    wiki_identity.require_writer(context)
        with pytest.raises(PermissionDenied):
            wiki_identity.require_writer(context)


def test_cost_1_at_the_limit_nothing_is_called_and_changed_sentences_are_marked(desk):
    from pheasant.telemetry import run_scope

    _built(desk)
    _write(desk, "ledger-2.md", "Harbor Ledger closes its books on the ninth day of each month.")
    _sync(desk)

    def spent(*_a: Any, **_k: Any) -> str:
        raise run_scope.WorkStopped("budget", "No room left.")

    desk["writer"].complete = spent
    _changed(desk)
    assert _tick(desk) == 1 and _tick(desk) == 0
    page = _page(desk)
    [marked] = [
        u
        for s in page["sections"]
        for b in s["blocks"]
        for u in b["sentences"]
        if u["state"] == "stale"
    ]
    assert "fifth" in marked["text"] and marked["note"]
    told = _index(desk)["wiki"]["progress"]
    assert told["stopped"] == "budget" and "limit" in told["why"]


def test_off_1_a_wiki_that_is_off_shows_nowhere_and_comes_back_compared(desk):
    _built(desk)
    _sync(desk)
    path = f"/kb/{KB}/wiki/harbor-ledger"
    _switch(desk, False)
    assert _index(desk)["pages"] == [] and _index(desk)["wiki"]["state"] == "off"
    assert _call(desk, "GET", path, "dana", None, 409)["code"] == "WIKI_OFF"
    assert (
        "off here"
        in _mcp(desk, "dana", "read_wiki_page", {"page": "harbor-ledger", "knowledge_base": KB})[
            "error"
        ]
    )
    _call(desk, "GET", f"/kb/{KB}/wiki/export", "dana", None, 409)
    _tick(desk)
    _write(desk, "ledger-4.md", "Harbor Ledger keeps twelve years of invoices.")
    _sync(desk)
    calls = len(desk["writer"].calls)
    _switch(desk, True)
    _call(desk, "GET", path, "dana", None, 409)
    _tick(desk)
    page = _page(desk)
    assert not any("ten years" in text for text in _texts(page))
    assert len(desk["writer"].calls) > calls


def test_off_2_only_an_admin_changes_the_switch_or_a_limit(desk):
    for name, value in (("wiki.enabled", False), ("wiki.monthly_limit", 99)):
        body = {"name": name, "value": value}
        _call(desk, "PUT", "/admin/settings", "dana", body, 403)
        _call(desk, "PUT", "/admin/settings", None, body, 401)
        told = _mcp(desk, "dana", "admin_settings", {"action": "set", **body})
        assert "security.manage" in told["error"]


def test_safe_1_a_sentence_resting_on_a_closed_document_is_left_out(desk, monkeypatch):
    monkeypatch.setattr(desk["context"].config.security, "acl_enforced", True)
    _built(desk)
    acl = json.dumps({"public": False, "principals": ["someone-else"]})
    with workspace_scope.system():
        desk["state"].execute(
            "UPDATE artifacts SET acl=? WHERE relative_path='ledger-3.md'", (acl,)
        )
    page = _page(desk)
    assert page["withheld"] == 1 and "Lisbon" not in json.dumps(page)
    assert "ledger-3" not in json.dumps(page)
    assert _index(desk)["pages"][0]["summary"] == ""


def test_safe_1_a_rewrite_waits_for_a_steward_when_asked_to(desk):
    _built(desk)
    body = {"name": "wiki.publishing", "value": "ask"}
    _call(desk, "PUT", "/admin/settings", "op", body)
    try:
        _write(desk, "ledger-2.md", "Harbor Ledger closes its books on the ninth day.")
        _sync(desk)
        _built(desk)
        assert any("fifth" in text for text in _texts(_page(desk)))
        _call(desk, "GET", f"/kb/{KB}/wiki/held", "eve", None, 403)
        [held] = _call(desk, "GET", f"/kb/{KB}/wiki/held", "dana")["held"]
        assert any("ninth" in text for text in held["added"]) and held["why"]
        _call(desk, "PATCH", f"/kb/{KB}/wiki/harbor-ledger", "dana", {"publish": True})
        assert any("ninth" in text for text in _texts(_page(desk)))
        _call(desk, "PATCH", f"/kb/{KB}/wiki/harbor-ledger", "dana", {"undo": True})
        assert any("fifth" in text for text in _texts(_page(desk)))
    finally:
        _call(desk, "PUT", "/admin/settings", "op", {**body, "value": None})


def test_off_1_a_deleted_page_is_kept_and_can_be_brought_back(desk):
    _built(desk)
    path = f"/kb/{KB}/wiki"
    _call(desk, "POST", f"{path}/remove", "dana", {"pages": ["harbor-ledger"]}, 403)
    gone = _call(desk, "POST", f"{path}/remove", "op", {"pages": ["harbor-ledger"]})
    assert gone["removed"] == ["harbor-ledger"]
    _call(desk, "GET", f"{path}/harbor-ledger", "dana", None, 404)
    _built(desk)
    assert _index(desk)["pages"] == []
    _call(desk, "POST", f"{path}/restore", "op", {"pages": ["harbor-ledger"]})
    assert len(_texts(_page(desk))) == 4
    _call(desk, "POST", f"{path}/remove", "op", {"pages": ["harbor-ledger"]})
    with workspace_scope.system(), workspace_scope.pool():
        assert wiki.purge(desk["context"], "9999-01-01T00:00:00+00:00") == 1
    assert _call(desk, "POST", f"{path}/restore", "op", {"pages": ["harbor-ledger"]}) == {
        "restored": []
    }


HARBOR, QUAY = "harbor-ledger", "quay-registry"
QUAYS = {
    "quay-registry-1.md": "Quay Registry lists every berth of the port.",
    "quay-registry-2.md": "Quay Registry opens at six in the morning.",
    "quay-registry-3.md": "Quay Registry is kept by the harbour master.",
    "quay-registry-4.md": "Quay Registry holds twenty years of arrivals.",
}


def _subject(name: str, documents: int, asked: int = 0, named: int = 0) -> Subject:
    return Subject(name, name.title(), name, "entity", documents, asked, named)


def _place(name: str, documents: int, state: str = "", kept: bool = False, **more: int) -> Place:
    page = {"slug": name, "state": state} if state else None
    return Place(_subject(name, documents, **more), page, kept)


def _titles(found: list[Subject]) -> list[str]:
    return [one.subject for one in found]


def test_a_wiki_holds_ten_topics_unless_an_admin_says_otherwise():
    assert WikiSettings().max_pages == 10
    line = wiki_plan.in_order([_place(f"topic {n:02}", 50 - n) for n in range(40)])
    assert _titles(wiki_plan.missing(line, 10)) == [f"topic {n:02}" for n in range(10)]


def test_a_name_the_documents_are_about_goes_before_one_every_page_has_in_passing():
    paths = [
        "news.example/2026/nvidia-joined-139-startup-deals.txt",
        "docs/nvidia_chip_rental.md",
        "a/b/umber-finch.html",
    ]
    named = wiki_plan.named_in(paths)
    assert named["nvidia"] == 2 and named["umber finch"] == 1 and named["linkedin"] == 0
    assert named["news"] == 0 and named[""] == 0
    about, passing = _subject("nvidia", 20, named=2), _subject("linkedin", 60)
    assert about.weight > passing.weight
    assert _subject("asked", 5, asked=4).weight > passing.weight
    for label in (
        "Latest news",
        "Copy Link",
        "0:00 to 0:08",
        "Page 2",
        "HTTP",
        "ValueError",
        "December",
    ):
        assert not wiki_plan._worth(label), label
    for label in ("Search", "HTTP retries", "Slide templates", "Harbor Ledger", "GPT-6"):
        assert wiki_plan._worth(label), label


def test_everyday_words_and_site_menus_get_no_page_and_real_topics_keep_theirs():
    weak = "WITHOUT|NEVER|Who we are|What we do|How to|BUSINESS|CONTACT|Our services|Services"
    menus = "Press release|Careers|Welcome|_Store|Between January and March"
    for label in f"{weak}|{menus}".split("|"):
        assert not wiki_plan._worth(label), label
    real = "SEARCH|Source|Model|PLAN|Admin|server|EVAL|REST|SDKs|WHO|JetStream|Case study"
    longer = "Business continuity|Contact lenses|Press brake|Home Depot|Search without an index"
    for label in f"{real}|{longer}|Customer support|.NET|The Contact Group".split("|"):
        assert wiki_plan._worth(label), label


def test_a_page_stays_until_another_topic_matters_clearly_more():
    near = [_place("old", 10, "published"), _place("new", 11)]
    assert wiki_plan.missing(wiki_plan.in_order(near), 1) == []
    clear = wiki_plan.in_order([_place("old", 10, "published"), _place("new", 10, named=1)])
    assert _titles(wiki_plan.missing(clear, 1)) == ["new"]
    assert wiki_plan.outranked(clear, 1) == []


def test_only_the_overflow_is_set_aside_and_never_what_a_person_keeps():
    line = wiki_plan.in_order(
        [
            _place("strong", 40, "published"),
            _place("middle", 20, "held"),
            _place("weak", 5, "published"),
            _place("mine", 1, "published", kept=True),
        ]
    )
    assert [page["slug"] for page in wiki_plan.outranked(line, 2)] == ["middle", "weak"]
    labels = [_place("page 2", 9, "published"), _place("http", 9, "published", kept=True)]
    assert [page["slug"] for page in wiki_plan.outranked(labels, 5)] == ["page 2"]
    kept = [_place(f"mine {n}", 1, "published", kept=True) for n in range(3)]
    line = wiki_plan.in_order([*kept, _place("strong", 40, "published")])
    assert [page["slug"] for page in wiki_plan.outranked(line, 2)] == ["strong"]


def test_a_page_set_aside_is_no_page_to_pay_for():
    line = wiki_plan.in_order([_place("back", 9, "set_aside"), _place("new", 5)])
    assert _titles(wiki_plan.missing(line, 2)) == ["new"]


@pytest.fixture
def one(desk: dict[str, Any]) -> Iterator[dict[str, Any]]:
    writer = desk["writer"]

    def complete(system: str, prompt: str, **_more: Any) -> str:
        section = "rewrite one section" in system
        title = re.search(r"^(?:Subject|Page): (.+)$", prompt, re.M).group(1)
        writer.calls.append("section" if section else title)
        lines = [] if section else ["## What it is"]
        for index, body in re.findall(r"\n\[(\d+)\] [^\n]+\n(.*?)(?=\n\n\[|\Z)", prompt, re.S):
            for sentence in re.findall(rf"{title} [^.\n]+\.", body):
                if sentence not in " ".join(lines):
                    lines.append(f"- {sentence} [{index}]")
        return "\n".join(lines)

    writer.complete = complete
    _most(desk, 1)
    yield desk
    _most(desk, None)


def _most(desk: dict[str, Any], pages: int | None) -> None:
    _call(desk, "PUT", "/admin/settings", "op", {"name": "wiki.max_pages", "value": pages})


def _slugs(told: dict[str, Any]) -> list[str]:
    return [page["slug"] for page in told["pages"]]


def _quays(desk: dict[str, Any], there: bool = True) -> None:
    for name, fact in QUAYS.items():
        _write(desk, name, fact) if there else (desk["folder"] / name).unlink()
    _sync(desk)


def test_a_stronger_topic_replaces_a_page_which_comes_back_without_being_written_again(one):
    assert _slugs(_built(one)) == [HARBOR]
    before = _texts(_page(one))
    _quays(one)
    told = _built(one)
    assert _slugs(told) == [QUAY] and told["wiki"]["pages"] == 1, told
    assert told["set_aside"] == [{"slug": HARBOR, "title": "Harbor Ledger"}]
    assert told["wiki"]["set_aside"] == 1 and "set_aside" not in _index(one, "eve")
    _call(one, "GET", f"/kb/{KB}/wiki/{HARBOR}", "dana", None, 404)
    listed = _mcp(one, "dana", "list_wiki_pages", {"knowledge_base": KB})
    assert _slugs(listed) == [QUAY] and listed["set_aside"] == told["set_aside"]
    _quays(one, False)
    one["writer"].calls.clear()
    assert _slugs(_built(one)) == [HARBOR]
    assert _texts(_page(one)) == before and one["writer"].calls == []


def test_a_pinned_page_is_not_replaced_and_a_pin_brings_one_back(one):
    _built(one)
    _quays(one)
    assert _slugs(_built(one)) == [QUAY]
    _call(one, "PATCH", f"/kb/{KB}/wiki/{HARBOR}", "eve", {"plan": "pin"}, 403)
    _call(one, "PATCH", f"/kb/{KB}/wiki/{HARBOR}", "dana", {"plan": "pin"})
    assert len(_texts(_page(one))) == 4
    told = _built(one)
    assert _slugs(told) == [HARBOR] and [p["slug"] for p in told["set_aside"]] == [QUAY]


def test_an_edited_page_is_not_replaced(one):
    page = _built(one) and _page(one)
    unit = page["sections"][0]["blocks"][0]["sentences"][0]
    change = {"sentence": unit["id"], "text": "Harbor Ledger can fly."}
    _call(one, "PATCH", f"/kb/{KB}/wiki/{HARBOR}", "dana", change)
    _quays(one)
    told = _built(one)
    assert _slugs(told) == [HARBOR] and "Quay Registry" not in one["writer"].calls


def test_more_pages_than_the_limit_are_set_aside_and_a_higher_limit_brings_them_back(one):
    _most(one, 5)
    _quays(one)
    assert set(_slugs(_built(one))) == {HARBOR, QUAY}
    _most(one, 1)
    assert _slugs(_built(one)) == [QUAY]
    one["writer"].calls.clear()
    _most(one, 5)
    assert set(_slugs(_built(one))) == {HARBOR, QUAY} and one["writer"].calls == []


def test_a_topic_the_documents_say_too_little_about_gives_its_place_to_the_next(one):
    write = one["writer"].complete

    def thin(system: str, prompt: str, **more: Any) -> str:
        return "" if "Subject: Quay Registry" in prompt else write(system, prompt, **more)

    one["writer"].complete = thin
    _quays(one)
    assert _slugs(_built(one)) == [HARBOR]
    told = _call(one, "POST", f"/kb/{KB}/wiki/compile", "op", {"limit": 1})
    assert told["status"] == "nothing" and "most relevant" in told["says"]


def test_one_topic_written_two_ways_gets_one_page(desk, monkeypatch):
    rows = [
        {"label": "STREAM", "type": "entity", "documents": 9},
        {"label": "Stream", "type": "entity", "documents": 6},
        {"label": "December", "type": "entity", "documents": 9},
        {"label": "WITHOUT", "type": "entity", "documents": 9},
        {"label": "Who we are", "type": "entity", "documents": 9},
    ]
    monkeypatch.setattr(wiki_plan, "_mentions", lambda *_a: rows)
    monkeypatch.setattr(wiki_plan, "_headings", lambda *_a: [])
    with workspace_scope.system(), workspace_scope.pool(), workers.act_as(workers.SYNCS):
        with kb_scope.bound_owner(desk["context"].state, KB):
            found = wiki_plan.subjects(desk["context"], 3, {})
    assert [(one.slug, one.documents) for one in found] == [("stream", 9)]


def test_a_page_stays_its_topics_when_the_other_way_to_write_it_leads(desk, monkeypatch):
    _built(desk)
    rows = [{"label": "HARBOR LEDGER", "type": "entity", "documents": 9}]
    monkeypatch.setattr(wiki_plan, "_mentions", lambda *_a: rows)
    monkeypatch.setattr(wiki_plan, "_headings", lambda *_a: [])
    monkeypatch.setattr(wiki_plan, "name_key", lambda label: f"another {label}".lower())
    with workspace_scope.system(), workspace_scope.pool(), workers.act_as(workers.SYNCS):
        with kb_scope.bound_owner(desk["context"].state, KB):
            [place] = wiki_plan.ranked(desk["context"], 3, {})
    assert place.standing and place.page["slug"] == "harbor-ledger"
