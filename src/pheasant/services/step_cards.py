from __future__ import annotations

import difflib
import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.assistant.request_reader import Step
from pheasant.persistence import agent_runs
from pheasant.persistence import approvals as approval_store
from pheasant.persistence import step_lists as store
from pheasant.persistence.agent_records import new_id
from pheasant.registry.kb_names import local_name
from pheasant.security.authorization import PermissionDenied
from pheasant.security.authorization import told as in_words
from pheasant.services import (
    ServiceContext,
    acting,
    agent_actions,
    agent_gate,
    agent_settings,
    approvals,
    deleting,
    manage_hear,
    manage_talk,
    page_tabs,
)
from pheasant.services.agent_scope import OutsideKnowledgeBase, Scope
from pheasant.services.errors import InvalidRequest, ServiceError

MOST = 100
OPTIONS = 5
PLAIN, SECOND, OWN = "plain", "second", "own"
_ABOUT = frozenset(
    {
        "source",
        "company",
        "documents",
        "name",
        "title",
        "titles",
        "watch",
        "page",
        "pages",
        "report",
    }
)
_MAKES = ("name", "company", "title", "website")
_PLACE = frozenset(
    {
        words.RENAME,
        words.DESCRIBE,
        words.SHOW_TO,
        words.OWNER,
        words.JOIN,
        words.LEAVE,
        words.KEEP,
        words.ARCHIVE,
        words.RESTORE,
        words.REMOVE,
        words.COPY,
    }
)
_WHOLE = frozenset({words.ARCHIVE, words.RESTORE, words.REMOVE, words.COPY})
UNSURE_SAYS = "It stopped in the middle of this, so I did not do it twice. Check it yourself."
_DIGITS = re.compile(r"\d[\d,.]*")


@dataclass
class Row:
    n: int
    said: Step
    state: str = store.READY
    action: dict[str, Any] = field(default_factory=dict)
    shown: dict[str, Any] = field(default_factory=dict)
    seen: str = ""
    after: tuple[int, ...] = ()
    deletes: list[deleting.Item] = field(default_factory=list)
    approval_id: str | None = None

    def kept(self) -> dict[str, Any]:
        return {
            "n": self.n,
            "said": {"do": self.said.do, **self.said.values},
            "action": self.action,
            "shown": self.shown,
            "seen": self.seen,
            "after": self.after,
            "goes_on": self.said.goes_on,
            "approval_id": self.approval_id,
            "state": self.state,
        }


def digest(*said: Any) -> str:
    return hashlib.sha256(json.dumps(said, sort_keys=True, default=str).encode()).hexdigest()[:24]


def seen_of(action: Mapping[str, Any], card: Any) -> str:
    warned = [_DIGITS.sub("#", one) for one in card.warnings]
    costs = [value for label, value in card.rows if "cost" in label.lower()]
    items = [one.get("address") for one in card.items]
    return digest(dict(action), card.title, card.state, items, warned, costs)


def plain(value: Any) -> str:
    return manage_hear._plain(str(value or ""))


def show(
    context: ServiceContext, action: dict[str, Any], scope: Scope
) -> tuple[dict[str, Any], str, list[deleting.Item]]:
    known = agent_actions.require(action["do"])
    deletes = deleting.items_of(context, action) if action["do"] in deleting.DOES else []
    card = manage_talk.card(context, action)
    items = card.items or (deleting.listed(deletes) if len(deletes) > 1 else [])
    place = manage_talk.place_of(context, action) or scope.here
    danger = card.danger or bool(deletes)
    shown = {
        "title": card.title,
        "rows": [{"label": label, "value": str(value)} for label, value in card.rows],
        "warnings": card.warnings,
        "confirm": card.confirm,
        "danger": danger,
        "level": known.level,
        "undo": known.undo or None,
        "cost": known.cost or None,
        "from_web": bool(action.get("from_web")),
        **({"items": items} if items else {}),
        **({"total": len(deletes)} if len(deletes) > len(items) > 0 else {}),
        **({"place": place} if place else {}),
        **scope.tag(place),
    }
    return shown, seen_of(action, card), deletes


def of_class(shown: Mapping[str, Any], second_press: bool) -> str:
    if shown.get("danger") or int(shown.get("level") or 0) >= agent_actions.DELETE:
        return OWN
    wary = int(shown.get("level") or 0) >= agent_actions.REACH or shown.get("cost")
    return SECOND if second_press and (wary or shown.get("warnings")) else PLAIN


def second_press(context: ServiceContext) -> bool:
    return bool(agent_settings.rules(context).second_press)


def _later(step: Step, n: int, needs: Iterable[int]) -> dict[str, Any]:
    known = agent_actions.of(step.do)
    named = ", ".join(str(one) for one in sorted(needs))
    return {
        "title": manage_talk.says(step),
        "rows": [
            {"label": key.replace("_", " ").capitalize(), "value": _said(value)}
            for key, value in step.values.items()
        ],
        "warnings": [],
        "confirm": known.does.rstrip("."),
        "danger": known.level >= agent_actions.DELETE,
        "level": known.level,
        "undo": known.undo or None,
        "cost": known.cost or None,
        "later": f"It names what step {named} makes, so its details are filled in then.",
    }


def _said(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(_said(one) for one in value)
    if isinstance(value, dict):
        return ", ".join(f"{key}: {_said(one)}" for key, one in value.items())
    return str(value)


def _makes(step: Step) -> set[str]:
    return {plain(step.values.get(key)) for key in _MAKES} - {""}


def _names(step: Step) -> set[str]:
    found: set[str] = set()
    for value in step.values.values():
        many = value if isinstance(value, (list, tuple)) else (value,)
        found |= {plain(one) for one in many if isinstance(one, str)}
    return found - {""}


def _touches(one: Row) -> tuple[set[tuple[str, str]], str]:
    values = one.action or one.said.values
    about = set()
    for key in _ABOUT & set(values):
        many = values[key] if isinstance(values[key], (list, tuple)) else (values[key],)
        about |= {(key.rstrip("s"), plain(local_name(str(name)))) for name in many}
    base = values.get("knowledge_base") or values.get("copy_from") or values.get("kb")
    return about, plain(base or one.shown.get("place"))


def _follows(rows: list[Row], one: Row) -> tuple[int, ...]:
    about, base = _touches(one)
    needs = set(one.said.after or ())
    for before in rows:
        theirs, their_base = _touches(before)
        pair = {before.said.do, one.said.do}
        same_base = bool(base) and base == their_base and (pair & _WHOLE or pair <= _PLACE)
        if about & theirs or same_base:
            needs.add(before.n)
    return tuple(sorted(n for n in needs if 0 < n < one.n))


def _choices(
    context: ServiceContext, heard: manage_hear.Heard | None, step: Step, scope: Scope
) -> list[dict[str, Any]]:
    if heard is not None and (heard.which or heard.near):
        named = (heard.which or heard.near)[:OPTIONS]
        return [{"label": scope.name(one), "values": {"kb": one}} for one in named]
    if said := step.values.get("source"):
        bases = [scope.here] if scope.here else list(scope.bases)
        held = {
            local_name(name): kb_id
            for kb_id in bases
            if kb_id
            for name in manage_hear._sources(context, kb_id)
        }
        near = {plain(name): name for name in held}
        found = difflib.get_close_matches(plain(said), near, OPTIONS, 0.4)
        found += [one for one in near if plain(said) in one and one not in found]
        return [
            {
                "label": near[one],
                "values": {
                    "source": near[one],
                    **({"kb": held[near[one]]} if scope.wide else {}),
                },
            }
            for one in found[:OPTIONS]
        ]
    return []


def _heard(
    context: ServiceContext, step: Step, scope: Scope
) -> tuple[manage_hear.Heard | None, str]:
    values = {key: value for key, value in step.values.items()}
    heard = manage_hear.settle(context, words.Managed(step.do, True, values), scope)
    if heard is None:
        return None, f"I could not tell what this names: {manage_talk.says(step)}"
    if heard.outside:
        raise OutsideKnowledgeBase(scope.name(scope.here or ""))
    if heard.which:
        return heard, "Say which knowledge base."
    if heard.near:
        return heard, f"I found no knowledge base called “{heard.said}”. Did you mean one of these?"
    return heard, heard.problem or ""


def resolve(context: ServiceContext, step: Step, scope: Scope) -> dict[str, Any]:
    heard, problem = _heard(context, step, scope)
    if problem or heard is None or heard.action is None:
        raise InvalidRequest(problem or f"I could not do: {manage_talk.says(step)}")
    return manage_talk.checked(heard.action)


def _row(context: ServiceContext, rows: list[Row], step: Step, scope: Scope) -> Row:
    one = Row(len(rows) + 1, step)
    makers = {before.n for before in rows if _makes(before.said) & _names(step)}
    heard: manage_hear.Heard | None = None
    problem = ""
    try:
        if step.settled:
            one.action = manage_talk.checked({"do": step.do, **step.values})
            one.shown, one.seen, one.deletes = show(context, one.action, scope)
            one.after = _follows(rows, one)
            return one
        heard, problem = _heard(context, step, scope)
        if step.do in words.READS and heard is not None and not problem:
            one.shown = {**_later(step, one.n, ()), "level": agent_actions.LOOK}
            one.shown.pop("later")
            one.after = tuple(before.n for before in rows)
            return one
        if not problem and heard is not None and heard.action is not None:
            one.action = manage_talk.checked(heard.action)
            one.shown, one.seen, one.deletes = show(context, one.action, scope)
            one.after = _follows(rows, one)
            return one
    except OutsideKnowledgeBase:
        raise
    except PermissionDenied as exc:
        one.state, problem = store.REFUSED, in_words(exc)
    except ServiceError as exc:
        problem = str(exc)
    if one.state != store.REFUSED and not makers and step.do == words.RESTORE and rows:
        makers = {before.n for before in rows if _names(before.said) & _names(step)}
    if one.state != store.REFUSED and makers:
        one.action = {}
        one.shown = _later(step, one.n, makers)
        one.after = tuple(sorted(makers | set(_follows(rows, one))))
        return one
    if one.state != store.REFUSED:
        one.state = store.UNCLEAR
    known = agent_actions.of(step.do)
    one.action = {}
    one.shown = {
        "title": manage_talk.says(step),
        "rows": [],
        "warnings": [],
        "confirm": "",
        "danger": False,
        "level": known.level,
        "undo": known.undo or None,
        "cost": known.cost or None,
        "problem": problem,
        "options": _choices(context, heard, step, scope) if one.state == store.UNCLEAR else [],
    }
    one.after = _follows(rows, one)
    return one


def rows_of(context: ServiceContext, steps: Iterable[Step], scope: Scope) -> list[Row]:
    rows: list[Row] = []
    for step in steps:
        rows.append(_row(context, rows, step, scope))
    if len(rows) > MOST:
        raise InvalidRequest(f"That is {len(rows)} steps; at most {MOST} at once.")
    return rows


def title_of(rows: list[dict[str, Any]], named: str = "") -> str:
    count = len(rows)
    if count == 1 and not named:
        return str(rows[0]["shown"]["title"])
    return f"{named}: {count} {'step' if count == 1 else 'steps'}" if named else f"{count} steps"


def prepare(
    context: ServiceContext,
    steps: Iterable[Step],
    scope: Scope,
    session: str,
    *,
    by_agent: bool = False,
    named: str = "",
    trigger: str = "asked",
    list_id: str | None = None,
    set_id: str | None = None,
    set_version: int | None = None,
    page: Mapping[str, Any] | None = None,
    rows: list[Row] | None = None,
) -> dict[str, Any]:
    rows = rows_of(context, steps, scope) if rows is None else rows
    kept = [one.kept() for one in rows]
    held = {
        "id": list_id or new_id("ls"),
        "principal": acting.person(None),
        "session_id": session,
        "approval_id": None,
        "scope": scope.kind,
        "kb_id": scope.here,
        "title": title_of(kept, named),
        "trigger": trigger,
        "set_id": set_id,
        "set_version": set_version,
        "page": dict(page or {}),
        "state": store.WAITING,
    }
    if trigger != "scheduled" and not any(one.state == store.READY for one in rows):
        held["state"] = store.ENDED
    store.add(context.state, held, kept)
    for one in rows:
        if one.deletes:
            own_approval(context, held, one, scope)
    ask(context, held["id"])
    return part(context, held["id"], by_agent)


def own_approval(context: ServiceContext, held: Mapping[str, Any], one: Row, scope: Scope) -> None:
    shown = {**one.shown, "action": one.action, "of_list": held["id"], "step": one.n}
    approval = approvals.ask(
        context,
        held["session_id"],
        shown,
        digest(held["id"], one.n, one.seen),
        (scope.kind, one.shown.get("place")),
        agent_gate.current(),
        one.deletes,
    )
    store.attach(context.state, held["id"], one.n, approval)


def to_press(rows: list[dict[str, Any]], second: bool) -> dict[str, list[dict[str, Any]]]:
    found: dict[str, list[dict[str, Any]]] = {PLAIN: [], SECOND: [], OWN: []}
    for one in rows:
        if one["state"] == store.READY and not one["pressed"]:
            found[of_class(one["shown"], second)].append(one)
    return found


def first_class(rows: list[dict[str, Any]], second: bool) -> list[dict[str, Any]]:
    found = to_press(rows, second)
    held_up = {one["n"] for one in (*found[SECOND], *found[OWN])}
    by_n = {one["n"]: one for one in rows}

    def free(one: dict[str, Any]) -> bool:
        return not any(n in held_up or (n in by_n and not free(by_n[n])) for n in one["after"])

    if any(free(one) for one in found[PLAIN]):
        return found[PLAIN]
    chosen = found[SECOND] or found[OWN]
    return sorted([*found[PLAIN], *chosen], key=lambda one: one["n"])


def told_rows(context: ServiceContext, list_id: str) -> list[dict[str, Any]]:
    second = second_press(context)
    return [told(one, second) for one in store.steps(context.state, list_id)]


def fill(context: ServiceContext, held: Mapping[str, Any], scope: Scope) -> None:
    rows = store.steps(context.state, held["id"])
    over = {one["n"] for one in rows if one["state"] in (store.DONE, store.FOLLOWING)}
    for one in rows:
        if one["state"] != store.READY or one["action"] or one["pressed"]:
            continue
        if one["said"]["do"] in words.READS or not set(one["after"]) <= over:
            continue
        values = {key: value for key, value in one["said"].items() if key != "do"}
        said = Step(one["said"]["do"], values, tuple(one["after"]), bool(one["goes_on"]))
        try:
            action = resolve(context, said, scope)
            shown, seen, deletes = show(context, action, scope)
        except (ServiceError, PermissionDenied) as exc:
            store.end_step(
                context.state, held["id"], one["n"], store.FAILED, {"error": in_words(exc)}
            )
            continue
        store.show_again(context.state, held["id"], one["n"], action, shown, seen, False)
        if deletes:
            row = Row(one["n"], said, shown=shown, action=action, deletes=deletes, seen=seen)
            own_approval(context, held, row, scope)


def code_of(rows: list[dict[str, Any]], held: Mapping[str, Any]) -> str:
    said = [[one["n"], one["state"], one["seen"], one["said"], one["pressed"]] for one in rows]
    return digest(held["id"], held["scope"], said)


def ask(context: ServiceContext, list_id: str) -> str | None:
    held = store.by_id(context.state, list_id)
    rows = store.steps(context.state, list_id)
    if held is None:
        return None
    second = second_press(context)
    chosen = first_class(rows, second)
    if not chosen:
        return None
    level = max(int(one["shown"].get("level") or 0) for one in chosen)
    if any(of_class(one["shown"], second) == OWN for one in chosen):
        level = agent_actions.DELETE
    elif level >= agent_actions.DELETE:
        level = agent_actions.REACH
    from pheasant.services.agent_gate import private_owner, safe

    waiting = [one for group in to_press(rows, second).values() for one in group]
    waiting.sort(key=lambda one: one["n"])
    places = {str(one["shown"]["place"]) for one in rows if one["shown"].get("place")}
    private = next(((kb, who) for kb in places if (who := private_owner(context, kb))), None)
    base = private[0] if private else held["kb_id"]
    shown = {
        "title": held["title"],
        "rows": [{"label": f"Step {one['n']}", "value": one["shown"]["title"]} for one in waiting],
        "warnings": list(
            dict.fromkeys(said for one in chosen for said in one["shown"]["warnings"])
        ),
        "danger": level == agent_actions.DELETE,
        "confirm": confirm(chosen),
        "list": list_id,
        "presses": [one["n"] for one in chosen],
    }
    values = {
        "session_id": held["session_id"],
        "step_id": agent_gate.current(),
        "principal": held["principal"],
        "kb_id": base,
        "private_owner": private[1] if private else None,
        "scope": held["scope"],
        "level": level,
        "code": code_of(rows, held),
        "action": chosen[0]["action"] or chosen[0]["said"],
        "then": [one["said"] for one in waiting if one["n"] != chosen[0]["n"]],
        "shown": safe(shown),
    }
    hours = float(agent_settings.rules(context).approval_hours)
    approval = approval_store.add(context.state, values, (), hours)
    store.asked(context.state, list_id, approval)
    if held["approval_id"]:
        agent_runs.moved(context.state, held["approval_id"], approval)
    return approval


def confirm(chosen: list[dict[str, Any]]) -> str:
    if len(chosen) == 1:
        return str(chosen[0]["shown"].get("confirm") or "Do it")
    return f"Do {len(chosen)} steps"


def told(one: dict[str, Any], second: bool) -> dict[str, Any]:
    shown = {key: value for key, value in one["shown"].items() if key != "from_web"}
    result = one["result"] or {}
    return {
        "n": one["n"],
        "do": one["said"].get("do"),
        **shown,
        "after": one["after"],
        "touches": page_tabs.touched(one["action"] or {}),
        "goes_on": bool(one["goes_on"]),
        "press": of_class(one["shown"], second),
        "pressed": bool(one["pressed"]),
        "state": one["state"],
        "says": result.get("says"),
        "error": UNSURE_SAYS if one["state"] == store.UNSURE else result.get("error"),
        "share": result.get("share"),
        "step": one["step_id"],
        "can_undo": bool(result.get("can_undo")) and one["state"] in (store.DONE, store.FOLLOWING),
        "started_at": one["started_at"],
        "finished_at": one["finished_at"],
        **({"ms": result["ms"]} if result.get("ms") is not None else {}),
    }


def part(context: ServiceContext, list_id: str, by_agent: bool = False) -> dict[str, Any]:
    held = store.by_id(context.state, list_id)
    rows = store.steps(context.state, list_id)
    assert held is not None
    second = second_press(context)
    waiting = [one for group in to_press(rows, second).values() for one in group]
    chosen = first_class(rows, second)
    waiting.sort(key=lambda one: one["n"])
    head = chosen[0] if chosen else rows[0]
    rest = [one for one in waiting if one["n"] != head["n"]]
    shown = head["shown"]
    asked = held["approval_id"] if chosen else None
    return {
        "type": "action",
        "action": head["action"] or head["said"],
        "title": shown["title"],
        "rows": shown["rows"],
        "warnings": shown["warnings"],
        **({"items": shown["items"]} if shown.get("items") else {}),
        **({"total": shown["total"]} if shown.get("total") else {}),
        "danger": bool(shown["danger"]),
        "confirm": shown["confirm"],
        "level": max((int(one["shown"]["level"]) for one in chosen), default=shown["level"]),
        "session": held["session_id"],
        "code": None if by_agent or not chosen else code_of(rows, held),
        **{key: shown[key] for key in ("knowledge_base", "knowledge_base_name") if key in shown},
        **(
            {
                "then": [one["said"] for one in rest],
                "then_says": [one["shown"]["title"] for one in rest],
            }
            if rest
            else {}
        ),
        **({"approval": asked, "link": approvals.link(context, asked)} if asked else {}),
        "list": list_id,
        "list_title": held["title"],
        "list_state": held["state"],
        "set": held["set_id"],
        "presses": [one["n"] for one in chosen],
        "press_says": confirm(chosen) if chosen else None,
        "steps": [told(one, second) for one in rows],
    }
