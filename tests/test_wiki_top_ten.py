# ruff: noqa: F811
from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

import pytest

pytest.importorskip("cryptography")

from pheasant.config.wiki import WikiSettings
from pheasant.services import wiki_plan
from pheasant.services.wiki_plan import Place, Subject
from tests.test_agent_approvals import _mcp, _sync, notes  # noqa: F401
from tests.test_agent_sessions import _call, region, shared  # noqa: F401
from tests.test_living_wiki import KB, _built, _index, _page, _texts, _write, desk  # noqa: F401

pytestmark = pytest.mark.module_database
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
    assert not wiki_plan._worth("Latest news") and not wiki_plan._worth("Copy Link")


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
