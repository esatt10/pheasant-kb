from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from pheasant.extensions import ChatAction
from pheasant.registry.kb_names import local_name, owner_of, qualify
from pheasant.services.errors import InvalidRequest

USE, SOURCES, ARTIFACTS = "knowledge.use", "sources.manage", "artifacts.manage"
SETTINGS, ADMIN, TUNING = "settings.manage", "security.manage", "tuning.manage"
EVALUATION, JOBS = "evaluation.manage", "jobs.manage"
TEXT, NUMBER, YES, LIST, MAPPING, SOURCE = "text", "number", "yes", "list", "mapping", "source"
ANY = "any"
LONGEST_TEXT = 8_000
MOST_LISTED = 50
_TRUE = frozenset({"true", "yes", "on", "1", "agree", "allow"})
_FALSE = frozenset({"false", "no", "off", "0", "decline", "refuse"})
Values = Mapping[str, Any]
Find = Callable[[Any, str, Any], Any]


@dataclass(frozen=True)
class Take:
    name: str
    said: str
    kind: str = TEXT
    needed: bool = True
    one_of: tuple[str, ...] = ()
    label: str = ""
    find: Find | None = None
    default: Any = None
    holds: tuple[str, ...] = ()

    def told(self) -> str:
        more = f"one of {', '.join(self.one_of)}" if self.one_of else self.said
        return f"{self.name} ({more})" if more else self.name


def source(needed: bool = True, said: str = "the source") -> Take:
    return Take("source", said, SOURCE, needed, label="Source")


def text(name: str, said: str, needed: bool = True, **more: Any) -> Take:
    return Take(name, said, TEXT, needed, **more)


def choice(name: str, said: str, *one_of: str, needed: bool = True, **more: Any) -> Take:
    return Take(name, said, TEXT, needed, one_of, **more)


def pick(rows: Iterable[Mapping[str, Any]], said: Any, what: str, *keys: str) -> dict[str, Any]:
    named = " ".join(str(said or "").split()).lower()
    if not named:
        raise InvalidRequest(f"Say which {what}.")
    held = [dict(row) for row in rows]
    named_by = [{str(row.get(key) or "").lower() for key in keys} - {""} for row in held]
    fits = [row for row, names in zip(held, named_by, strict=True) if named in names]
    fits = fits or [
        row
        for row, names in zip(held, named_by, strict=True)
        if any(named in name for name in names)
    ]
    if not fits:
        raise InvalidRequest(f"I found no {what} called “{said}”.")
    if len(fits) > 1:
        listed = ", ".join(str(row.get(keys[0]) or row.get(keys[-1])) for row in fits[:5])
        raise InvalidRequest(f"“{said}” could be {listed}. Say which {what}.")
    return fits[0]


def held_source(context: Any, kb_id: str, said: Any) -> str:
    configured = context.config.knowledge_base_id
    name = qualify(kb_id, str(said).strip(), configured)
    if owner_of(name, configured) != kb_id or context.state.get_source(name) is None:
        raise InvalidRequest(f"I found no source called “{local_name(str(said))}”.")
    return name


def _listed(value: Any) -> list[Any]:
    held = [one.strip() for one in value.split(",")] if isinstance(value, str) else list(value)
    kept = [one for one in held if one not in (None, "")]
    if len(kept) > MOST_LISTED:
        raise InvalidRequest(f"Name at most {MOST_LISTED} at a time.")
    return kept


def yes(value: Any, said: str) -> bool:
    if isinstance(value, bool):
        return value
    lowered = str(value).strip().lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise InvalidRequest(f"Say yes or no for {said}.")


def _number(value: Any, said: str) -> float | int:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise InvalidRequest(f"Say {said} as a number.") from None
    return int(number) if number.is_integer() else number


def _read(context: Any, kb_id: str, take: Take, value: Any) -> Any:
    if take.kind == SOURCE:
        return held_source(context, kb_id, value)
    if take.kind == NUMBER:
        value = _number(value, take.said)
    elif take.kind == YES:
        value = yes(value, take.said)
    elif take.kind == LIST:
        value = _listed(value)
    elif take.kind == MAPPING:
        if not isinstance(value, Mapping) or not value:
            raise InvalidRequest(f"Say {take.said} as names with values.")
        value = dict(value)
    elif take.kind != ANY:
        value = str(value).strip()
        if len(value) > LONGEST_TEXT:
            raise InvalidRequest(f"{take.said.capitalize()} is too long.")
        if take.one_of:
            value = value.lower().replace(" ", "_").replace("-", "_")
            if value not in take.one_of:
                raise InvalidRequest(f"Say {take.said}: {', '.join(take.one_of)}.")
    return take.find(context, kb_id, value) if take.find is not None else value


def _settler(takes: tuple[Take, ...]) -> Callable[[Any, str, Values], dict[str, Any]]:
    def settle(context: Any, kb_id: str, values: Values) -> dict[str, Any]:
        settled: dict[str, Any] = {}
        for take in takes:
            value = values.get(take.name)
            if value in (None, "", [], {}):
                if take.needed:
                    raise InvalidRequest(f"Say {take.said}.")
                if take.default is not None:
                    settled[take.name] = take.default
                continue
            found = _read(context, kb_id, take, value)
            if isinstance(found, dict) and "_settled" in found:
                settled.update(found["_settled"])
            else:
                settled[take.name] = found
        return settled

    return settle


def shown(value: Any) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, Mapping):
        return ", ".join(f"{key}: {shown(one)}" for key, one in value.items())
    if isinstance(value, (list, tuple)):
        return ", ".join(shown(one) for one in value)
    return local_name(str(value))


def _carder(
    title: str,
    confirm: str,
    takes: tuple[Take, ...],
    after: str,
    warn: str,
    danger: bool,
    look: Callable[[Any, str, Values], Values] | None,
) -> Callable[[Any, str, Values], dict[str, Any]]:
    named = {take.name: take.label or take.name.replace("_", " ").capitalize() for take in takes}

    def card(context: Any, kb_id: str, action: Values) -> dict[str, Any]:
        told = dict(look(context, kb_id, action)) if look is not None else {}
        said = {name: shown(value) for name, value in action.items()}
        said = {**dict.fromkeys(named, ""), **said, **dict(told.get("names") or {})}
        rows = [
            (label, str(said[name]))
            for name, label in named.items()
            if action.get(name) not in (None, "", [], {}) and name in said
        ]
        return {
            "title": title.format(**said),
            "confirm": confirm,
            "rows": [*rows, *(told.get("rows") or ()), *([("After", after)] if after else [])],
            "warnings": [*([warn] if warn else []), *(told.get("warnings") or ())],
            "danger": danger,
            "state": told.get("state"),
            "items": told.get("items") or [],
        }

    return card


def back(do: str, *names: str, **fixed: Any) -> Callable[[Any, str, Values], dict[str, Any]]:
    def undo(_context: Any, kb_id: str, action: Values) -> dict[str, Any]:
        kept = {name: action[name] for name in names if name in action}
        return {"do": do, "knowledge_base": kb_id, **kept, **fixed}

    return undo


def act(
    name: str,
    does: str,
    title: str,
    confirm: str,
    run: Callable[[Any, str, Values], str | Values],
    *takes: Take,
    area: str,
    level: int,
    right: str,
    undo: str,
    example: str,
    covers: tuple[str, ...],
    after: str = "",
    warn: str = "",
    cost: str = "",
    whole: bool = False,
    schedulable: bool = True,
    look: Callable[[Any, str, Values], Values] | None = None,
    returns: Callable[[Any, str, Values], Values | None] | None = None,
    follow: Callable[[Any, str, Values], Values] | None = None,
) -> ChatAction:
    return ChatAction(
        name,
        does,
        tuple(dict.fromkeys(name for take in takes for name in (take.name, *take.holds))),
        ", ".join(take.told() for take in takes),
        _settler(takes),
        _carder(title, confirm, takes, after, warn, level >= 5, look),
        run,
        level=level,
        right=right,
        undo=undo,
        example=example,
        area=area,
        back=returns,
        plain=False,
        covers=covers,
        whole=whole,
        cost=cost,
        schedulable=schedulable,
        follow=follow,
    )


def desk(context: Any) -> Any:
    held = getattr(context, "desk", None)
    if held is None:
        raise InvalidRequest("This works only where the app itself runs. Ask again in the app.")
    return held


def says_started(started: Mapping[str, Any], what: str) -> str:
    job = started.get("job_id") or started.get("id")
    return f"{what}. Follow it as job {job}." if job else f"{what}."


def on_desk(call: str, says: str, *names: str) -> Callable[[Any, str, Values], str]:
    def run(context: Any, _kb: str, action: Values) -> str:
        desk(context).do(call, **{name: action[name] for name in names if name in action})
        return says.format(**{key: shown(value) for key, value in action.items()})

    return run
