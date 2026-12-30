from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pheasant.assistant import request_reader, set_words
from pheasant.assistant.request_reader import Step
from pheasant.extensions import PageItem, ReadySet, installed_extensions
from pheasant.persistence import action_sets as store
from pheasant.persistence import step_lists
from pheasant.security.authorization import allowed, require_permission
from pheasant.services import (
    ServiceContext,
    acting,
    agent_actions,
    agent_page,
    agent_scope,
    approvals,
    audit,
    kb_scope,
    page_tabs,
    step_blanks,
    step_cards,
)
from pheasant.services.errors import (
    InvalidRequest,
    NothingToDo,
    ServiceError,
    SetBroken,
    SetChanged,
    SetLimit,
    SetNameTaken,
    SetNeedsValue,
    SetNotFound,
)

MOST_SETS = 100
MOST_STEPS = request_reader.MOST_STEPS
LONGEST_NAME, LONGEST_ABOUT = 80, 300
READY, MINE, SHARED = "ready", "mine", "shared"
PREFIX = "ready:"
STEP = "sets.run"
SHARE = "artifacts.manage"
BUILT_IN = (
    ReadySet(
        "read-failed-again",
        "Read again whatever failed",
        "Every source whose last read failed is read again.",
        "sources",
        ({"do": "sync_source", "source": "{failed_sources}"},),
    ),
    ReadySet(
        "settle-held-changes",
        "Settle held changes",
        "Publish every wiki page that waits for a decision. Each one is on the card.",
        "wiki",
        ({"do": "wiki.publish", "page": "{held_pages}"},),
    ),
)


def slug_of(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60]


def mark_of(do: str) -> str:
    known = agent_actions.of(do)
    said = [known.name, known.level, known.right, sorted(step_blanks.fields_of(do))]
    return hashlib.sha256(json.dumps(said).encode()).hexdigest()[:16]


def _ready(one: ReadySet) -> dict[str, Any]:
    return {
        "id": f"{PREFIX}{one.name}",
        "slug": one.name,
        "name": one.title,
        "about": one.about,
        "tab": one.tab,
        "owner": None,
        "shared_kb": None,
        "version": 1,
        "state": store.ACTIVE,
        "steps": [dict(step) for step in one.steps],
        "actions": {str(step["do"]): mark_of(str(step["do"])) for step in one.steps},
        "runs": 0,
        "last_run_at": None,
        "on_card": True,
    }


def ready() -> list[dict[str, Any]]:
    added = (one for extension in installed_extensions() for one in extension.sets)
    return [_ready(one) for one in (*BUILT_IN, *added)]


def _bases(context: ServiceContext) -> list[str]:
    from pheasant.services import workspace_search

    return [str(one) for one in workspace_search.visible(context)]


def _seen(context: ServiceContext, away: bool = False) -> list[dict[str, Any]]:
    return store.seen(context.state, approvals._names(context), _bases(context), away)


def _own(context: ServiceContext, held: Mapping[str, Any]) -> bool:
    return held["owner"] in approvals._names(context)


def _origin(context: ServiceContext, held: Mapping[str, Any]) -> str:
    if held["owner"] is None:
        return READY
    return MINE if _own(context, held) else SHARED


def every(context: ServiceContext) -> list[dict[str, Any]]:
    held = _seen(context)
    order = {MINE: 0, SHARED: 1}
    held.sort(key=lambda one: (order[_origin(context, one)], one["name"].lower()))
    return [*held, *ready()]


def find(context: ServiceContext, named: str) -> dict[str, Any]:
    said = str(named or "").strip()
    held = every(context)
    for one in held:
        if one["id"] == said:
            return one
    wanted = slug_of(said.removeprefix("set:"))
    for one in held:
        if wanted and wanted in (one["slug"], slug_of(one["name"])):
            return one
    raise SetNotFound(said[:LONGEST_NAME])


def _own_set(context: ServiceContext, named: str, away: bool = False) -> dict[str, Any]:
    require_permission("knowledge.use")
    if away:
        rows = [one for one in _seen(context, True) if _own(context, one)]
        wanted = slug_of(named)
        held = next((one for one in rows if named == one["id"] or wanted == one["slug"]), None)
    else:
        held = find(context, named)
    if held is None or held["owner"] is None or not _own(context, held):
        raise SetNotFound(str(named)[:LONGEST_NAME])
    return held


def steps_of(held: Mapping[str, Any]) -> tuple[Step, ...]:
    return step_blanks.known_steps(list(held["steps"]), MOST_STEPS)


def on_card(context: ServiceContext) -> list[dict[str, Any]]:
    return [one for one in _seen(context) if _own(context, one) and one["on_card"]]


def problem(held: Mapping[str, Any]) -> str | None:
    known = agent_actions.every()
    for n, one in enumerate(held["steps"], 1):
        do = str(one.get("do") or "")
        if do not in known:
            return f"step {n} uses an action that is not here any more."
        if held["actions"].get(do) != mark_of(do):
            return f"what step {n} does changed since the set was saved."
    return None


def _blank_label(name: str) -> str:
    if name in page_tabs.groups():
        return page_tabs.groups()[name].label
    return f"the open {page_tabs.kinds()[name].label.lower()}"


def _blanks(steps: Iterable[Step]) -> list[dict[str, Any]]:
    found = []
    for name in step_blanks.names(steps):
        if name in page_tabs.groups():
            found.append({"name": name, "label": page_tabs.groups()[name].label, "from": "itself"})
        elif name in page_tabs.kinds():
            label = page_tabs.kinds()[name].label.lower()
            found.append({"name": name, "label": label, "from": "page"})
    return found


def _worded(value: Any) -> str:
    said = step_cards._said(value)
    known = {*page_tabs.groups(), *page_tabs.kinds()}
    for name in step_blanks.named_in(said) & known:
        said = said.replace(f"{{{name}}}", _blank_label(name))
    return said


def step_says(step: Step) -> str:
    does = agent_actions.of(step.do).does.rstrip(".")
    named = [_worded(value) for value in step.values.values() if value not in (None, "", [], {})]
    return f"{does}: {', '.join(named[:2])}" if named else does


def _step_shown(n: int, raw: Mapping[str, Any], step: Step | None) -> dict[str, Any]:
    known = agent_actions.of(str(raw.get("do")))
    values = step.values if step else {}
    return {
        "n": n,
        "do": raw.get("do"),
        "does": known.does.rstrip("."),
        "values": values,
        "with": [
            {"label": key.replace("_", " ").capitalize(), "value": _worded(value)}
            for key, value in values.items()
        ],
        "after": list(step.after) if step else [],
        "goes_on": bool(step and step.goes_on),
        "level": known.level,
        "cost": known.cost or None,
        "undo": known.undo or None,
        "right": known.right,
        "allowed": allowed(known.right),
    }


def shown(context: ServiceContext, held: Mapping[str, Any]) -> dict[str, Any]:
    broken = problem(held)
    raw = [dict(one) for one in held["steps"]]
    steps: Sequence[Step | None] = [None] * len(raw) if broken else steps_of(held)
    rows = [_step_shown(n, *one) for n, one in enumerate(zip(raw, steps, strict=True), 1)]
    origin = _origin(context, held)
    return {
        "id": held["id"],
        "slug": held["slug"],
        "name": held["name"],
        "about": held["about"],
        "tab": held["tab"] or None,
        "origin": origin,
        "owner": held["owner"],
        "shared_with": held["shared_kb"],
        "on_card": held["on_card"],
        "version": int(held["version"]),
        "state": held["state"],
        "can_edit": origin == MINE,
        "steps": rows,
        "blanks": _blanks([one for one in steps if one]),
        "problem": f"{broken[0].upper()}{broken[1:]}" if broken else None,
        "not_allowed": [one["n"] for one in rows if not one["allowed"]],
        "runs": int(held["runs"]),
        "last_run_at": held["last_run_at"],
    }


def listing(context: ServiceContext, tab: str | None = None, away: bool = False) -> dict[str, Any]:
    require_permission("knowledge.use")
    held = [one for one in _seen(context, True) if _own(context, one)] if away else every(context)
    told = [shown(context, one) for one in held if tab in (None, "", one["tab"])]
    blanks = [
        *(
            {"name": one.name, "label": one.label, "from": "page"}
            for one in page_tabs.kinds().values()
        ),
        *(
            {"name": one.name, "label": one.label, "from": "itself"}
            for one in page_tabs.groups().values()
        ),
    ]
    return {
        "sets": told,
        "most": MOST_SETS,
        "steps": MOST_STEPS,
        "each": step_blanks.MOST_EACH,
        "blanks": blanks,
        "tabs": [{"name": one.name, "label": one.label} for one in page_tabs.tabs().values()],
    }


def read(context: ServiceContext, named: str) -> dict[str, Any]:
    require_permission("knowledge.use")
    held = find(context, named)
    told = shown(context, held)
    if held["owner"] is not None:
        told["versions"] = [
            {
                "version": int(one["version"]),
                "name": one["name"],
                "about": one["about"],
                "made_by": one["made_by"],
                "made_at": one["made_at"],
                "steps": one["steps"],
            }
            for one in store.versions(context.state, held["id"])
        ]
    return told


@dataclass(frozen=True)
class Draft:
    name: str
    steps: tuple[dict[str, Any], ...]
    about: str = ""
    tab: str = ""


def _checked(context: ServiceContext, draft: Draft) -> dict[str, Any]:
    name = " ".join(str(draft.name or "").split())
    if not name or not slug_of(name):
        raise InvalidRequest("Give the set a name.")
    if len(name) > LONGEST_NAME:
        raise InvalidRequest(f"Keep the name under {LONGEST_NAME} characters.")
    steps = step_blanks.known_steps([dict(one) for one in draft.steps], MOST_STEPS)
    known = {*page_tabs.groups(), *page_tabs.kinds()}
    if unknown := [one for one in step_blanks.names(steps) if one not in known]:
        raise InvalidRequest(f"There is no blank called {unknown[0]}.")
    if draft.tab and draft.tab not in page_tabs.tabs():
        raise InvalidRequest(f"There is no tab called {draft.tab[:40]}.")
    kept = []
    for n, step in enumerate(steps, 1):
        fields = step_blanks.fields_of(step.do)
        if extra := sorted(set(step.values) - set(fields)):
            raise InvalidRequest(f"Step {n} does not take {', '.join(extra)}.")
        if any(not 0 < one < n for one in step.after):
            raise InvalidRequest(f"Step {n} can only wait for a step before it.")
        kept.append(_raw(step))
    from pheasant.services.agent_gate import safe

    return {
        "name": name,
        "about": " ".join(str(draft.about or "").split())[:LONGEST_ABOUT],
        "tab": draft.tab or _tab_of(steps),
        "steps": safe(kept),
        "actions": {step.do: mark_of(step.do) for step in steps},
        "made_by": acting.person(None),
    }


def _raw(step: Step) -> dict[str, Any]:
    return {
        "do": step.do,
        **step.values,
        **({"after": list(step.after)} if step.after else {}),
        **({"if_fails": "go on"} if step.goes_on else {}),
    }


def _tab_of(steps: Iterable[Step]) -> str:
    wanted = set(step_blanks.names(steps))
    for tab in page_tabs.tabs().values():
        if wanted & {one.name for one in (*tab.kinds, *tab.groups)}:
            return tab.name
    return ""


def _said(context: ServiceContext, did: str, set_id: str, name: str) -> None:
    audit.record(context.state, f"action_set.{did}", "action_set", set_id, details={"name": name})


def save(context: ServiceContext, draft: Draft) -> dict[str, Any]:
    require_permission("knowledge.use")
    values = _checked(context, draft)
    try:
        set_id = store.add(
            context.state, acting.person(None), slug_of(values["name"]), values, MOST_SETS
        )
    except store.NameTaken:
        raise SetNameTaken(values["name"]) from None
    except store.TooManySets:
        raise SetLimit(MOST_SETS) from None
    _said(context, "saved", set_id, values["name"])
    return read(context, set_id)


def edit(
    context: ServiceContext,
    named: str,
    *,
    version: int | None = None,
    name: str | None = None,
    about: str | None = None,
    tab: str | None = None,
    steps: Sequence[Mapping[str, Any]] | None = None,
    on_card: bool | None = None,
) -> dict[str, Any]:
    held = _own_set(context, named)
    if on_card is not None:
        store.put_on_card(context.state, held["id"], on_card)
    if any(one is not None for one in (name, about, tab, steps)):
        draft = Draft(
            held["name"] if name is None else name,
            tuple(dict(one) for one in (held["steps"] if steps is None else steps)),
            held["about"] if about is None else about,
            held["tab"] if tab is None else tab,
        )
        values = _checked(context, draft)
        at = int(held["version"] if version is None else version)
        try:
            if not store.edit(context.state, held["id"], at, slug_of(values["name"]), values):
                raise SetChanged
        except store.NameTaken:
            raise SetNameTaken(values["name"]) from None
        _said(context, "edited", held["id"], values["name"])
    return read(context, held["id"])


def share(context: ServiceContext, named: str, knowledge_base: str | None) -> dict[str, Any]:
    require_permission(SHARE)
    held = _own_set(context, named)
    kb_id = context.knowledge_base(knowledge_base) if knowledge_base else None
    if kb_id is not None and kb_id not in _bases(context):
        raise InvalidRequest(f"You cannot share with {knowledge_base}.")
    store.share(context.state, held["id"], kb_id)
    _said(context, "shared" if kb_id else "unshared", held["id"], held["name"])
    return read(context, held["id"])


def put_away(context: ServiceContext, named: str) -> dict[str, Any]:
    held = _own_set(context, named)
    store.put_away(context.state, held["id"])
    _said(context, "put_away", held["id"], held["name"])
    return {"id": held["id"], "name": held["name"], "state": store.AWAY}


def bring_back(context: ServiceContext, named: str) -> dict[str, Any]:
    held = _own_set(context, named, away=True)
    try:
        store.bring_back(context.state, held["id"])
    except store.NameTaken:
        raise SetNameTaken(held["name"]) from None
    _said(context, "brought_back", held["id"], held["name"])
    return read(context, held["id"])


def from_list(context: ServiceContext, list_id: str, name: str, about: str = "") -> dict[str, Any]:
    require_permission("knowledge.use")
    steps, tab = steps_in(context, list_id)
    return save(context, Draft(name, tuple(steps), about, tab))


def steps_in(context: ServiceContext, list_id: str) -> tuple[list[dict[str, Any]], str]:
    held = step_lists.get(context.state, list_id, approvals._names(context))
    if held is None:
        raise InvalidRequest("There are no steps here to keep yet.")
    rows = [
        one
        for one in step_lists.steps(context.state, list_id)
        if one["state"] not in (step_lists.UNCLEAR, step_lists.REFUSED)
    ]
    if not rows:
        raise InvalidRequest("None of those steps can be kept.")
    page = _page_of(context, held)
    return _general(rows, page, held["kb_id"]), page.tab.name if page else ""


def _page_of(context: ServiceContext, held: Mapping[str, Any]) -> agent_page.Page | None:
    kept = held["page"] or {}
    if not kept.get("tab"):
        return None
    scope = agent_scope.resolve(context, held["scope"], held["kb_id"])
    said = {
        "tab": kept["tab"],
        **{
            place: [{"kind": kind, "id": named} for kind, named in kept.get(place) or ()]
            for place in ("open", "picked")
        },
    }
    try:
        return agent_page.read(context, agent_page.given(said), scope)
    except ServiceError:
        return None


def _general(
    rows: Sequence[Mapping[str, Any]], page: agent_page.Page | None, here: str | None
) -> list[dict[str, Any]]:
    held = page.chosen if page is not None else ()
    made: list[dict[str, Any]] = []
    places: dict[int, int] = {}
    for row in rows:
        values = {key: one for key, one in row["said"].items() if key != "do"}
        kept = {key: _blanked(key, one, held) for key, one in values.items()}
        blanks = {name for one in kept.values() for name in step_blanks.named_in(one)}
        for one in held:
            if one.kind.name in blanks:
                kept = {
                    key: value
                    for key, value in kept.items()
                    if one.kind.takes(key) or value != one.item.values.get(key)
                }
        if here is not None:
            kept = {key: value for key, value in kept.items() if (key, value) != ("kb", here)}
        after = sorted({places[n] for n in row["after"] if n in places})
        step = _raw(Step(str(row["said"]["do"]), kept, tuple(after), bool(row["goes_on"])))
        same = next((n for n, one in enumerate(made, 1) if blanks and _alike(one, step)), None)
        if same is None:
            made.append(step)
        places[row["n"]] = same or len(made)
    return made


def _alike(one: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    return {k: v for k, v in one.items() if k != "after"} == {
        k: v for k, v in other.items() if k != "after"
    }


def _blanked(key: str, value: Any, held: Sequence[agent_page.Held]) -> Any:
    if isinstance(value, (list, tuple)):
        kept = [_blanked(key, one, held) for one in value]
        return list(dict.fromkeys(kept)) if all(isinstance(one, str) for one in kept) else kept
    if not isinstance(value, str):
        return value
    for one in held:
        if one.kind.takes(key) and value in (one.item.values.get(key), one.item.name, one.id):
            return f"{{{one.kind.name}}}"
    for one in held:
        if len(one.item.name) > 2:
            named = rf"(?<!\w){re.escape(one.item.name)}(?!\w)"
            value = re.sub(named, lambda _, kind=one.kind.name: f"{{{kind}}}", value)
    return value


def _given(context: ServiceContext, kb_id: str, kind: str, said: Any) -> list[PageItem]:
    known = page_tabs.kinds()[kind]
    many = said if isinstance(said, (list, tuple)) else [said]
    found = []
    for one in many:
        text = str(one).strip()
        if not text:
            continue
        try:
            with kb_scope.bound(kb_id):
                item = known.find(context, kb_id, text)
        except (ServiceError, PermissionError, LookupError, ValueError):
            item = None
        found.append(item or PageItem(text, {known.key: text}))
    return found


def filled(
    context: ServiceContext,
    held: Mapping[str, Any],
    scope: agent_scope.Scope,
    page: agent_page.Page | None,
    values: Mapping[str, Any] | None = None,
) -> tuple[Step, ...]:
    if broken := problem(held):
        raise SetBroken(held["name"], broken)
    steps = steps_of(held)
    wanted = _blanks(steps)
    given = {str(key): one for key, one in (values or {}).items() if one not in (None, "", [])}
    if unknown := sorted(set(given) - {one["name"] for one in wanted}):
        raise InvalidRequest(f"{held['name']} has no blank called {unknown[0]}.")
    here = scope.here or context.config.knowledge_base_id
    with kb_scope.bound(here):
        found = agent_page.blanks(
            context, page, [one["name"] for one in wanted if one["name"] not in given]
        )
    for name, said in given.items():
        if name in page_tabs.groups():
            raise InvalidRequest(f"{held['name']} finds {page_tabs.groups()[name].label} itself.")
        found[name] = _given(context, here, name, said)
    missing = [one["label"] for one in wanted if one["name"] not in found]
    if missing:
        raise SetNeedsValue(held["name"], missing)
    made = step_blanks.expand(steps, found)
    if not made:
        empty = next(one["label"] for one in wanted if not found[one["name"]])
        raise NothingToDo(empty)
    return made


def heard(context: ServiceContext, text: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    if len(text) > 300:
        return None
    held = every(context)
    found = set_words.runs(text, [one["name"] for one in held])
    if found is None:
        return None
    name, given = found
    one = next(one for one in held if one["name"].lower() == name.lower())
    return one, _values_said(one, given)


def scheduled(
    context: ServiceContext, held: Mapping[str, Any], values: Mapping[str, Any], page: Any
) -> dict[str, Any]:
    if broken := problem(held):
        raise SetBroken(held["name"], broken)
    asked = [one for one in _blanks(steps_of(held)) if one["from"] == "page"]
    given = {str(key): value for key, value in values.items() if value not in (None, "", [])}
    if unknown := sorted(set(given) - {one["name"] for one in asked}):
        raise InvalidRequest(f"{held['name']} has no blank called {unknown[0]}.")
    for one in asked:
        if one["name"] not in given and page is not None:
            ids = [each.id for each in page.chosen if each.kind.name == one["name"]]
            given |= {one["name"]: ids} if ids else {}
    if missing := [one["label"] for one in asked if one["name"] not in given]:
        raise SetNeedsValue(held["name"], missing)
    return {
        "do": STEP,
        "set": held["id"],
        "name": held["name"],
        "version": int(held["version"]),
        "with": {
            name: [str(each) for each in (one if isinstance(one, (list, tuple)) else [one])]
            for name, one in given.items()
        },
    }


def lines(held: Mapping[str, Any], values: Mapping[str, Any]) -> list[dict[str, Any]]:
    told = []
    for n, (raw, step) in enumerate(zip(held["steps"], steps_of(held), strict=True), 1):
        one = _step_shown(n, raw, step)
        said = ", ".join(str(each["value"]) for each in one["with"])
        for name, given in values.items():
            named = " and ".join(str(each).rpartition("/")[2] for each in given)
            said = said.replace(_blank_label(name), named)
        told.append({**one, "says": f"{one['does']}: {said}" if said else one["does"]})
    return told


def _values_said(held: Mapping[str, Any], given: str) -> dict[str, Any]:
    if not given:
        return {}
    asked = [] if problem(held) else [b for b in _blanks(steps_of(held)) if b["from"] == "page"]
    if len(asked) != 1:
        raise InvalidRequest(
            f"{held['name']} takes nothing by name."
            if not asked
            else f"{held['name']} needs more than one thing. Open them first."
        )
    return {asked[0]["name"]: set_words.several(given)}


def offered(context: ServiceContext, page: agent_page.Page) -> list[dict[str, Any]]:
    here = page.knowledge_base or context.config.knowledge_base_id
    kinds = {one.kind.name for one in page.chosen}
    found = []
    for held in every(context):
        if held["tab"] != page.tab.name or problem(held):
            continue
        wanted = _blanks(steps_of(held))
        if any(one["from"] == "page" and one["name"] not in kinds for one in wanted):
            continue
        if page.chosen and not any(one["from"] == "page" for one in wanted):
            continue
        with kb_scope.bound(here):
            if not all(_any(context, one["name"]) for one in wanted if one["from"] == "itself"):
                continue
        found.append({"label": held["name"], "set": held["id"]})
    return found


def _any(context: ServiceContext, group: str) -> bool:
    try:
        return bool(list(page_tabs.groups()[group].every(context, context.knowledge_base())))
    except (ServiceError, PermissionError):
        return False
