from __future__ import annotations

import json
import statistics
import time
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pheasant.assistant import request_reader as reader
from pheasant.extensions import PageItem
from pheasant.services import agent_lookups, agent_page, manage_more, page_tabs, request_plan

WHOLE, TAB = "every action", "the tab's actions first"
WAYS = (WHOLE, TAB)
NAMES = """KNOWLEDGE BASES (id | name | state | sources)
- field-notes (open now) | Field notes | active | handbook, support, pricing, guides
- market-research | Market research | active | surveys, reports
- old-trials | Old trials | active | trial-2024"""


@dataclass(frozen=True)
class Case:
    text: str
    tab: str
    kind: str
    steps: tuple[dict[str, str], ...] = ()
    open: tuple[str, ...] = ()
    picked: tuple[str, ...] = ()

    @property
    def page(self) -> agent_page.Page:
        return agent_page.Page(
            page_tabs.tabs()[self.tab],
            "field-notes",
            tuple(_held(one) for one in self.open),
            tuple(_held(one) for one in self.picked),
        )


@dataclass(frozen=True)
class Scored:
    case: Case
    right: bool
    asked: int
    took_ms: float
    first_ms: float | None
    said: str


def _held(named: str) -> agent_page.Held:
    kind, _, name = named.partition(":")
    return agent_page.Held(page_tabs.kinds()[kind], name, PageItem(name))


def read(path: Path) -> list[Case]:
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return [
        Case(**{key: tuple(one) if isinstance(one, list) else one for key, one in line.items()})
        for line in lines
    ]


def _fits(wanted: dict[str, str], step: reader.Step) -> bool:
    if step.do != wanted["do"]:
        return False
    here = {"field-notes", "field notes", "this"}
    for key, value in wanted.items():
        if key == "do" or not value:
            continue
        said = json.dumps(step.values.get(key) or "", ensure_ascii=False).lower()
        if key == "kb" and value == "Field notes" and said.strip('"') in {"", *here}:
            continue
        named = value.lower()
        if named not in said and named.replace(" ", "-") not in said:
            return False
    return True


def right(case: Case, plan: reader.Plan | None) -> bool:
    if plan is None or plan.kind != case.kind:
        return False
    if case.kind != reader.DO:
        return True
    left = list(plan.steps)
    if len(left) != len(case.steps):
        return False
    for wanted in case.steps:
        found = next((one for one in left if _fits(wanted, one)), None)
        if found is None:
            return False
        left.remove(found)
    return True


class _First:
    def __init__(self, known: set[str]) -> None:
        self.known, self.written, self.started = known, "", time.perf_counter()
        self.at: float | None = None

    def __call__(self, delta: str) -> None:
        self.written += delta
        if self.at is None and reader.begun(self.written, self.known):
            self.at = (time.perf_counter() - self.started) * 1000

    def restart(self) -> None:
        self.written = ""


def ask(case: Case, llm: Any, way: str) -> Scored:
    extra = manage_more.described()
    lookups = (agent_lookups.described(False), agent_lookups.known(False))
    only = request_plan.fits(case.page) if way == TAB else frozenset()
    first = _First({*reader.OPERATIONS, *extra})
    before, asked = agent_page.told(case.page), 1
    plan = reader.plan(case.text, NAMES, before, llm, extra, lookups, only, first)
    if only and (plan is None or plan.kind == reader.MORE):
        first.restart()
        asked = 2
        plan = reader.plan(case.text, NAMES, before, llm, extra, lookups, on_text=first)
    took = (time.perf_counter() - first.started) * 1000
    said = (
        "no plan"
        if plan is None
        else ", ".join(f"{one.do} {json.dumps(dict(one.values))}" for one in plan.steps)
        or plan.kind
    )
    return Scored(case, right(case, plan), asked, took, first.at, said)


def run(cases: Sequence[Case], llm: Any, way: str, at_once: int) -> list[Scored]:
    with ThreadPoolExecutor(at_once) as pool:
        return list(pool.map(lambda case: ask(case, llm, way), cases))


def _share(found: Iterable[Scored]) -> str:
    held = list(found)
    return f"{sum(one.right for one in held)}/{len(held)}"


def _middle(values: Iterable[float | None]) -> int | None:
    held = [one for one in values if one is not None]
    return round(statistics.median(held)) if held else None


def summary(found: Sequence[Scored]) -> dict[str, Any]:
    many = [one for one in found if len(one.case.steps) > 1]
    single = [one for one in found if len(one.case.steps) == 1]
    return {
        "right": _share(found),
        "several_steps_right": _share(many),
        "one_step_right": _share(single),
        "not_a_change_right": _share(one for one in found if not one.case.steps),
        "asked_twice": sum(one.asked > 1 for one in found),
        "plan_ms": _middle(one.took_ms for one in found),
        "several_steps_plan_ms": _middle(one.took_ms for one in many),
        "several_steps_first_step_ms": _middle(one.first_ms for one in many),
        "wrong": [{"said": one.case.text, "got": one.said} for one in found if not one.right],
    }


ROWS = (
    ("right", "Right"),
    ("several_steps_right", "Right, several steps"),
    ("one_step_right", "Right, one step"),
    ("not_a_change_right", "Right, not a change"),
    ("asked_twice", "Asked again with every action"),
    ("plan_ms", "Middle plan, ms"),
    ("several_steps_plan_ms", "Middle plan of several steps, ms"),
    ("several_steps_first_step_ms", "Middle first step of several, ms"),
)


def markdown(result: dict[str, Any]) -> str:
    ways = result["ways"]
    lines = [
        f"## Agent requests: {result['requests']}",
        "",
        "| | " + " | ".join(ways) + " |",
        "|---|" + "---|" * len(ways),
    ]
    for key, label in ROWS:
        cells = ("-" if one[key] is None else str(one[key]) for one in ways.values())
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    for way, one in ways.items():
        if one["wrong"]:
            lines += ["", f"Wrong with {way}:", ""]
            lines += [f"- {held['said']}: {held['got']}" for held in one["wrong"]]
    return "\n".join(lines) + "\n"
