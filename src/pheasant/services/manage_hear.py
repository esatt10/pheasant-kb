from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.registry.kb_names import local_name, owner_of
from pheasant.services import (
    ServiceContext,
    deleting,
    kb_scope,
    knowledge_bases,
    manage_more,
    virtual_kbs,
)
from pheasant.services.agent_scope import Scope
from pheasant.services.errors import InvalidRequest, ServiceError

MOST_NAMED = 8
_ELSEWHERE = frozenset(
    {
        words.CREATE,
        words.COPY,
        words.COMBINE,
        words.ARCHIVE,
        words.RESTORE,
        words.REMOVE,
        words.COPY_SOURCE,
        words.MOVE_SOURCE,
        words.KBS,
    }
)
_THIS = frozenset({"this", "it", "here", "this one"})
SOURCE_ONLY = frozenset(
    {
        words.REMOVE_SOURCE,
        words.SYNC,
        words.PAUSE,
        words.RESUME,
        words.STOP,
        words.SCHEDULE,
    }
)
_ON_VIRTUAL = frozenset({words.KBS, words.KB, words.REMOVE, words.COMBINE})
_NAME_IT = {words.ARCHIVE, words.REMOVE, words.RESTORE, words.COPY_SOURCE, words.MOVE_SOURCE}
NAME_ONE = "Create a knowledge base called Q3 launch for 30 days"


@dataclass(frozen=True)
class Heard:
    managed: words.Managed
    action: dict[str, Any] | None = None
    problem: str | None = None
    options: tuple[str, ...] = ()
    outside: bool = False
    which: tuple[str, ...] | None = None
    said: str = ""
    near: tuple[str, ...] = ()


def _plain(value: str) -> str:
    return " ".join(value.lower().replace("-", " ").replace("_", " ").split())


def _bases(context: ServiceContext) -> list[dict[str, Any]]:
    held = knowledge_bases.list_all(context)
    kept = [one for one in held if one["kind"] not in {"served", virtual_kbs.KIND, "task"}]
    return kept + virtual_kbs.mine(context)


def fits(context: ServiceContext, do: str, kb_id: str | None) -> None:
    if not kb_id or do in _ON_VIRTUAL:
        return
    held = virtual_kbs.find(context, str(kb_id))
    if held is not None:
        raise InvalidRequest(
            f"{held['name']} is a virtual knowledge base: it reads "
            f"{virtual_kbs.listed(held['origins'])} and has no sources of its own, so that does "
            "not work on it. I can say what it reads or remove it. Change what it reads in Builder."
        )


def _base(context: ServiceContext, named: str, here: str | None = None) -> dict[str, Any] | None:
    wanted = _plain(named).removesuffix(deleting.LEAVING_SAID).strip()
    bases = _bases(context)
    if wanted in _THIS:
        return next((one for one in bases if one["id"] == here), None)
    if given := [one for one in bases if one["id"] == named.strip()]:
        return given[0]
    shorter = wanted.removesuffix(" knowledge base")
    for said in (wanted, shorter, shorter.removesuffix(" kb")):
        exact = [one for one in bases if said in (_plain(one["id"]), _plain(one["name"]))]
        if exact:
            return exact[0] if len(exact) == 1 else None
    return None


def _sources(context: ServiceContext, kb_id: str) -> list[str]:
    names = kb_scope.sources_of(context.state, kb_id, context.config.knowledge_base_id)
    return [name for name in names if not name.startswith("__")]


def _source(context: ServiceContext, kb_id: str, named: str) -> str | None:
    wanted = _plain(named)
    found = [n for n in _sources(context, kb_id) if wanted in (_plain(n), _plain(local_name(n)))]
    return found[0] if len(found) == 1 else None


def find_base(context: ServiceContext, named: str, scope: Scope) -> str | None:
    found = _base(context, named, scope.here)
    return found["id"] if found else None


def hear(context: ServiceContext, text: str, scope: Scope) -> Heard | None:
    managed = words.read(text)
    if managed is None:
        return None
    sure = managed.said_kind or " source " in f" {text.lower()} "
    return settle(context, replace(managed, said_kind=sure), scope)


def settle(context: ServiceContext, managed: words.Managed, scope: Scope) -> Heard | None:
    if scope.wide:
        return _settle(context, managed, scope)
    if managed.said_kind and managed.do in _ELSEWHERE:
        return Heard(managed, outside=True)
    heard = _settle(context, managed, scope)
    if heard is None or heard.outside or not _outside(context, managed.do, heard.action, scope):
        return heard
    return Heard(managed, outside=True)


def _owner_of(context: ServiceContext, source: str) -> str:
    return context.knowledge_base(owner_of(source, context.config.knowledge_base_id))


def _outside(context: ServiceContext, do: str, action: dict[str, Any] | None, scope: Scope) -> bool:
    if do in _ELSEWHERE:
        return True
    action = action or {}
    touched = {str(action[key]) for key in ("knowledge_base", "copy_from") if action.get(key)}
    if source := action.get("source"):
        touched.add(_owner_of(context, str(source)))
    return bool(touched - {scope.here})


def _place(
    context: ServiceContext, managed: words.Managed, values: dict[str, Any], scope: Scope
) -> str | Heard | None:
    if scope.here is not None:
        return scope.here
    if manage_more.whole(managed.do):
        return context.config.knowledge_base_id
    if named := values.get("source"):
        target = values.get("knowledge_base")
        held = [k for k in scope.bases if k != target and _source(context, k, named)]
        if len(held) == 1:
            return held[0]
        if not held:
            if not managed.said_kind:
                return None
            return Heard(managed, problem=f"I found no source called “{named}”.")
        return Heard(managed, which=tuple(held))
    if manage_more.takes(managed.do):
        return _place_by_trying(context, managed, values, scope)
    return Heard(managed, which=scope.bases)


def _place_by_trying(
    context: ServiceContext, managed: words.Managed, values: dict[str, Any], scope: Scope
) -> str | Heard:
    fits, problem = [], None
    for kb_id in scope.bases:
        try:
            manage_more.settle(context, kb_id, managed.do, dict(values), None)
        except ServiceError as exc:
            problem = problem or exc
        else:
            fits.append(kb_id)
    if not fits and problem is not None:
        raise problem
    return fits[0] if len(fits) == 1 else Heard(managed, which=tuple(fits))


def _hear_many(
    context: ServiceContext, managed: words.Managed, values: dict[str, Any], scope: Scope
) -> Heard | None:
    if values.get("what") == deleting.BASES:
        if not scope.wide:
            return Heard(managed, outside=True)
        return Heard(managed, action={"do": managed.do, **deleting.settled(values)})
    place = scope.here
    if named := values.pop("kb", None):
        base = _base(context, named, scope.here)
        if base is None:
            return _unknown_base(context, managed, named, scope, sure=True)
        place = base["id"]
    place = place or _place(context, managed, values, scope)
    if not isinstance(place, str):
        return place
    if named := values.get("source"):
        values["source"] = _source(context, place, named)
        if values["source"] is None:
            return _unknown_source(context, managed, place, named)
    kept = deleting.settled({**values, "knowledge_base": place})
    return Heard(managed, action={"do": managed.do, **kept})


def _settle(context: ServiceContext, managed: words.Managed, scope: Scope) -> Heard | None:
    values = _typed(managed.values)
    if managed.do == words.DELETE_MANY:
        return _hear_many(context, managed, values, scope)
    if managed.do in (words.KBS, words.SPENT):
        return Heard(managed)
    if managed.do == words.USED:
        return _hear_usage(context, managed, scope)
    if managed.do == words.CREATE and not values.get("name"):
        return Heard(managed, problem="What should it be called? For example:", options=(NAME_ONE,))
    if managed.do == words.CREATE and values.get("targets"):
        values["targets"] = [
            str(one.get("address") or "") if isinstance(one, dict) else one
            for one in values["targets"]
        ]
    if managed.do == words.COMBINE:
        return _hear_combine(context, managed, values, scope)
    for said, key in (("kb", "knowledge_base"), ("copy_from", "copy_from"), ("origin", "origin")):
        if (named := values.pop(said, None)) is None:
            continue
        base = _base(context, named, scope.here)
        if base is None:
            return _unknown_base(context, managed, named, scope, sure=said == "copy_from")
        if not scope.wide and base["id"] != scope.here:
            return Heard(managed, outside=True)
        values[key] = base["id"]
    in_place = managed.do in SOURCE_ONLY or manage_more.takes(managed.do)
    if managed.do == words.COPY:
        target = "copy_from"
        values.setdefault(target, values.pop("knowledge_base", None) or "")
    elif in_place or managed.do in (words.COPY_SOURCE, words.MOVE_SOURCE):
        target = "origin"
        if in_place and "knowledge_base" in values:
            values[target] = values.pop("knowledge_base")
    else:
        target = "knowledge_base"
    named_first = managed.do in _NAME_IT and target == "knowledge_base"
    if not values.get(target) and managed.do != words.CREATE and not named_first:
        place = _place(context, managed, values, scope)
        if not isinstance(place, str):
            return place
        values[target] = place
    for key in ("knowledge_base", "copy_from", "origin"):
        fits(context, managed.do, values.get(key))
    origin = values.pop("origin", "")
    if "source" in values:
        source = _source(context, origin, values["source"])
        if source is None:
            return _unknown_source(context, managed, origin, values["source"])
        values["source"] = source
    if manage_more.takes(managed.do):
        settled = manage_more.settle(context, origin, managed.do, values, values.get("source"))
        return Heard(managed, action={"do": managed.do, **settled})
    return Heard(managed, action={"do": managed.do, **values})


def _typed(said: dict[str, Any]) -> dict[str, Any]:
    kept: dict[str, Any] = {}
    for key, value in said.items():
        if value in (None, "", []):
            continue
        if key in {"days", "hours"}:
            try:
                kept[key] = int(value)
            except (TypeError, ValueError):
                raise InvalidRequest(f"Say the {key} as a number.") from None
            if not 0 < kept[key] <= 10_000:
                raise InvalidRequest(f"Say a number of {key} above 0.")
        elif isinstance(value, (dict, bool)):
            kept[key] = value
        elif isinstance(value, (list, tuple)):
            kept[key] = [one if isinstance(one, dict) else str(one) for one in value]
        else:
            kept[key] = str(value)
    for key in ("targets", "bases"):
        if isinstance(kept.get(key), str):
            kept[key] = [kept[key]]
    return kept


def _hear_combine(
    context: ServiceContext, managed: words.Managed, values: dict[str, Any], scope: Scope
) -> Heard | None:
    ids = []
    for named in values.get("bases") or []:
        base = _base(context, named, scope.here)
        if base is None:
            return _unknown_base(context, managed, named, scope, sure=True)
        ids.append(base["id"])
    if not ids:
        return Heard(managed, problem="Say which knowledge bases it should read.")
    if not values.get("name"):
        return Heard(managed, problem="What should it be called? Say it with the request.")
    bases = list(dict.fromkeys(ids))
    return Heard(managed, action={"do": managed.do, "name": values["name"], "bases": bases})


def _hear_usage(context: ServiceContext, managed: words.Managed, scope: Scope) -> Heard | None:
    named = managed.values.get("source")
    if named is None:
        return Heard(managed)
    place = _place(context, managed, {"source": named}, scope)
    if not isinstance(place, str):
        return place
    source = _source(context, place, named)
    if source is None:
        return None
    return Heard(words.Managed(managed.do, managed.said_kind, {**managed.values, "source": source}))


def _unknown_base(
    context: ServiceContext,
    managed: words.Managed,
    named: str,
    scope: Scope,
    sure: bool = False,
) -> Heard | None:
    if scope.wide and scope.here is None and _plain(named) in _THIS:
        return Heard(managed, which=scope.bases)
    if not (managed.said_kind or sure):
        return None
    if not scope.wide:
        return Heard(managed, outside=True)
    if near := virtual_kbs.nearest(named, _bases(context)):
        return Heard(managed, said=named, near=tuple(one["id"] for one in near[:MOST_NAMED]))
    names = ", ".join(one["name"] for one in _bases(context)[:MOST_NAMED])
    return Heard(managed, problem=f"I found no knowledge base called “{named}”. You have: {names}.")


def _unknown_source(
    context: ServiceContext, managed: words.Managed, kb_id: str, named: str
) -> Heard | None:
    if not managed.said_kind:
        return None
    held = [local_name(name) for name in _sources(context, kb_id)][:MOST_NAMED]
    listed = f"It has: {', '.join(held)}." if held else "It has no sources yet."
    return Heard(managed, problem=f"I found no source called “{named}” in {kb_id}. {listed}")
