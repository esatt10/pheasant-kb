from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pheasant.assistant import request_reader
from pheasant.assistant.request_reader import Step
from pheasant.extensions import PageItem
from pheasant.services import agent_actions, manage_more
from pheasant.services.errors import InvalidRequest

MOST_EACH = 25
_BLANK = re.compile(r"\{([a-z][a-z_]{0,39})\}")
_FIELD = re.compile(r"[a-z_]+")
Found = Mapping[str, Sequence[PageItem]]


def fields_of(do: str) -> tuple[str, ...]:
    if (offered := manage_more.offered().get(do)) is not None:
        return offered.fields
    said = request_reader.OPERATIONS.get(do, ("", ""))[1]
    return tuple(_FIELD.match(one.strip())[0] for one in _split(said) if one.strip())


def _split(said: str) -> list[str]:
    return re.sub(r"\([^()]*(?:\([^()]*\)[^()]*)*\)", "", said).split(",")


def named_in(value: Any) -> set[str]:
    if isinstance(value, str):
        return set(_BLANK.findall(value))
    if isinstance(value, Mapping):
        return {name for one in value.values() for name in named_in(one)}
    if isinstance(value, (list, tuple)):
        return {name for one in value for name in named_in(one)}
    return set()


def names(steps: Iterable[Step], known: Iterable[str] | None = None) -> list[str]:
    found: dict[str, None] = {}
    for step in steps:
        for value in step.values.values():
            found |= dict.fromkeys(sorted(named_in(value)))
    return [name for name in found if known is None or name in known]


def _exact(value: Any) -> str | None:
    found = _BLANK.fullmatch(value.strip()) if isinstance(value, str) else None
    return found[1] if found else None


def _filled(key: str, value: Any, held: Mapping[str, PageItem], found: Found) -> Any:
    if (name := _exact(value)) in held:
        return held[str(name)].values.get(key, held[str(name)].name)
    if isinstance(value, str):
        return _BLANK.sub(lambda said: held[said[1]].name if said[1] in held else said[0], value)
    if isinstance(value, Mapping):
        return {name: _filled(name, one, held, found) for name, one in value.items()}
    if isinstance(value, (list, tuple)):
        many: list[Any] = []
        for one in value:
            if (name := _exact(one)) in found:
                many += [item.values.get(key, item.name) for item in found[str(name)]]
            else:
                many.append(_filled(key, one, held, found))
        return many
    return value


def _walks(step: Step, found: Found) -> str | None:
    used: set[str] = set()
    for value in step.values.values():
        if isinstance(value, (list, tuple)):
            used |= {name for one in value if _exact(one) is None for name in named_in(one)}
        else:
            used |= named_in(value)
    many = sorted(name for name in used if name in found and len(found[name]) != 1)
    if len(many) > 1:
        raise InvalidRequest(
            f"One step can go through one group of things, not {' and '.join(many)} at once."
        )
    return many[0] if many else None


def expand(steps: Sequence[Step], found: Found) -> tuple[Step, ...]:
    for name in names(steps, found):
        if len(found[name]) > MOST_EACH:
            raise InvalidRequest(
                f"That is {len(found[name])} things for one step; at most {MOST_EACH} at once."
            )
    made: list[Step] = []
    copies: dict[int, tuple[str | None, list[int]]] = {}
    for n, step in enumerate(steps, 1):
        walk = _walks(step, found)
        items = found[walk] if walk else (None,)
        numbers = []
        for index, item in enumerate(items):
            named = names([step], found)
            held = {name: found[name][0] for name in named if len(found[name]) == 1}
            if walk and item is not None:
                held[walk] = item
            values = {key: _filled(key, one, held, found) for key, one in step.values.items()}
            after = _after(step, copies, walk, index)
            made.append(Step(step.do, _more(step, values, held), after, step.goes_on, step.settled))
            numbers.append(len(made))
        copies[n] = (walk, numbers)
    return tuple(made)


def _after(
    step: Step, copies: Mapping[int, tuple[str | None, list[int]]], walk: str | None, index: int
) -> tuple[int, ...]:
    needs: list[int] = []
    for n in step.after:
        theirs, numbers = copies.get(n, (None, []))
        needs += [numbers[index]] if walk and theirs == walk else numbers
    return tuple(needs)


def _more(step: Step, values: dict[str, Any], held: Mapping[str, PageItem]) -> dict[str, Any]:
    known = fields_of(step.do)
    for value in step.values.values():
        name = _exact(value)
        if name not in held:
            continue
        for key, one in held[str(name)].values.items():
            if key in known and key not in values:
                values[key] = one
    return values


def known_steps(raw: Any, most: int = request_reader.MOST_STEPS) -> tuple[Step, ...]:
    if not isinstance(raw, list) or not raw:
        raise InvalidRequest("Give at least one step.")
    if len(raw) > most:
        raise InvalidRequest(f"That is {len(raw)} steps; at most {most}.")
    actions = agent_actions.every()
    for one in raw:
        do = one.get("do") if isinstance(one, Mapping) else None
        if do not in actions:
            raise InvalidRequest(f"There is no action called “{str(do or '')[:80]}”.")
    return request_reader.steps_of([dict(one) for one in raw], set(actions), most)
