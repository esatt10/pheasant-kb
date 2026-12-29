from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import quote

from pheasant.services import ServiceContext, kb_scope, virtual_kbs
from pheasant.services.errors import InvalidRequest, ServiceError

KNOWLEDGE_BASE, WORKSPACE = "knowledge_base", "workspace"
KINDS = (KNOWLEDGE_BASE, WORKSPACE)
MOST_CHOICES = 8
_IN = re.compile(r"^in\s+[\"“]?(?P<name>[^:\n]{1,120}?)[\"”]?\s*:\s*(?P<rest>\S.*)$", re.I | re.S)
_TABLES = {
    "prepared_items": "SELECT DISTINCT kb_id FROM prepared_items WHERE person=?",
    "schedules": "SELECT DISTINCT kb_id FROM schedules WHERE owner=?",
}


class OutsideKnowledgeBase(ServiceError):
    status = 409
    code = "OUTSIDE_KNOWLEDGE_BASE"

    def __init__(self, name: str) -> None:
        super().__init__(f"This works only in {name}. Use the Agent tab for other knowledge bases.")


@dataclass(frozen=True)
class Scope:
    kind: str
    names: dict[str, str]
    here: str | None = None

    @property
    def wide(self) -> bool:
        return self.kind == WORKSPACE

    @property
    def bases(self) -> tuple[str, ...]:
        return tuple(self.names)

    @property
    def across(self) -> bool:
        return self.wide and self.here is None and len(self.names) > 1

    def name(self, kb_id: str) -> str:
        return self.names.get(kb_id, kb_id)

    def at(self, kb_id: str) -> Scope:
        return replace(self, here=kb_id)

    def tag(self, kb_id: str | None) -> dict[str, str]:
        if not self.wide or not kb_id or len(self.names) < 2:
            return {}
        return {"knowledge_base": kb_id, "knowledge_base_name": self.name(kb_id)}


def _names(context: ServiceContext, bases: Iterable[str]) -> dict[str, str]:
    configured = context.config.knowledge_base_id
    held = {
        str(row["id"]): str(row["name"] or row["id"])
        for row in context.state.rows("SELECT id, name FROM knowledge_bases")
    }
    held[configured] = context.config.knowledge_base_name
    return {kb_id: held.get(kb_id, kb_id) for kb_id in bases}


def _opened(context: ServiceContext, named: str | None) -> str:
    wanted = named or kb_scope.requested()
    if wanted and virtual_kbs.find(context, wanted) is not None:
        return wanted
    return context.knowledge_base(named)


def resolve(
    context: ServiceContext,
    kind: str | None = None,
    knowledge_base: str | None = None,
    sources: Iterable[str] = (),
) -> Scope:
    kind = str(kind or "").strip().lower()
    if kind and kind not in KINDS:
        raise InvalidRequest(f"scope must be one of {', '.join(KINDS)}")
    named = str(knowledge_base or "").strip()
    bounds = kb_scope.endpoint_bounds()
    if bounds is not None and bounds[0] == "kb":
        kind = KNOWLEDGE_BASE
    if not kind:
        kind = KNOWLEDGE_BASE if named or kb_scope.requested() else WORKSPACE
    if kind == KNOWLEDGE_BASE:
        here = _opened(context, named or None)
        return Scope(kind, _names(context, [here]), here)
    from pheasant.services import workspace_search

    bases = workspace_search.visible(context)
    if across := kb_scope.across():
        bases = [one for one in bases if one in across]
    if not bases:
        raise InvalidRequest("There is no knowledge base you can open.")
    scope = Scope(kind, _names(context, bases))
    owners = {kb_scope.owner_of(one, context.config.knowledge_base_id) for one in sources if one}
    if named:
        return scope.at(_opened(context, named))
    if len(owners) == 1 and owners <= set(bases):
        return scope.at(owners.pop())
    return scope.at(bases[0]) if len(bases) == 1 else scope


def within(scope: Scope, bases: Iterable[str]) -> Scope:
    chosen = {name: scope.names[name] for name in bases if name in scope.names}
    if not scope.across or not chosen:
        return scope
    return replace(scope, names=chosen, here=next(iter(chosen)) if len(chosen) == 1 else None)


def said_where(text: str) -> tuple[str, str] | None:
    found = _IN.match(text)
    return (found["name"].strip(), found["rest"].strip()) if found else None


def holding(context: ServiceContext, scope: Scope, table: str, who: str) -> list[str]:
    if scope.here is not None:
        return [scope.here]
    held = {str(row["kb_id"]) for row in context.state.rows(_TABLES[table], (who,))}
    return [kb_id for kb_id in scope.bases if kb_id in held]


def each(scope: Scope, bases: Iterable[str]) -> Iterator[str]:
    for kb_id in bases:
        with kb_scope.bound(kb_id):
            yield kb_id


def which(scope: Scope, text: str, candidates: Iterable[str] = ()) -> list[dict[str, Any]]:
    chosen = list(candidates) or list(scope.bases)
    named = [scope.name(kb_id) for kb_id in chosen]
    options = [
        {
            "label": name,
            "say": f"In {name if named.count(name) == 1 and ':' not in name else kb_id}: {text}",
        }
        for kb_id, name in zip(chosen, named, strict=True)
    ][:MOST_CHOICES]
    more = " Or start with “In”, its name and a colon." if len(chosen) > MOST_CHOICES else ""
    return [
        {"type": "text", "text": f"Which knowledge base?{more}", "tone": "plain"},
        {"type": "choices", "options": options},
    ]


def hand_over(scope: Scope, text: str) -> list[dict[str, Any]]:
    name = scope.name(scope.here or "")
    said = f"This chat works only in **{name}**. The Agent tab works in all your knowledge bases."
    return [
        {"type": "text", "text": said, "tone": "plain"},
        {"type": "link", "label": "Do it in the Agent tab", "to": f"/agent?say={quote(text)}"},
    ]
