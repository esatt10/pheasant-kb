from __future__ import annotations

import json
import logging
import re
import uuid
from difflib import SequenceMatcher
from typing import Any

from pheasant.persistence import fluid as storage
from pheasant.registry.kb_names import KB_ID, owned_source_names
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, builder_models, composed_storage, fluid
from pheasant.services.errors import InvalidRequest

logger = logging.getLogger(__name__)
KIND = "composed"
_WORDS = re.compile(r"[a-z0-9]+")
_GENERIC = frozenset({"kb", "kbs", "kn", "knowledge", "base", "bases", "virtual", "the", "my"})
ALIKE = 0.8


def _reads(expression: Any) -> list[str]:
    if isinstance(expression, list):
        found = [name for one in expression for name in _reads(one)]
    elif not isinstance(expression, dict):
        found = []
    elif expression.get("type") == "leaf":
        found = [str(expression.get("kb") or "")]
    elif expression.get("type") == "ref":
        found = [str(expression.get("id") or "")]
    else:
        found = [name for one in expression.values() for name in _reads(one)]
    return [name for name in dict.fromkeys(found) if name]


def _entry(name: str, revision: int, expression: Any) -> dict[str, Any]:
    return {
        "id": name,
        "name": name,
        "description": None,
        "kind": KIND,
        "lifecycle": "active",
        "visibility": "private",
        "owner": None,
        "expires_at": None,
        "source_count": 0,
        "documents": 0,
        "revision": revision,
        "origins": _reads(expression),
    }


def mine(context: ServiceContext) -> list[dict[str, Any]]:
    from pheasant.services import fluid_cut

    if not fluid_cut.pilot_enabled():
        return []
    try:
        held = builder_models.models(context)["models"]
    except ValueError:
        return []
    configured = context.config.knowledge_base_id
    return [
        _entry(one["id"], one["revision"], one["expression"])
        for one in held
        if KB_ID.match(one["id"])
        and one["id"] != configured
        and not fluid_cut.native_name(context.state, one["id"])
    ]


def find(context: ServiceContext, kb_id: str) -> dict[str, Any] | None:
    return next((one for one in mine(context) if one["id"] == kb_id), None)


def others(context: ServiceContext) -> int:
    from pheasant.services import fluid_cut

    if not fluid_cut.pilot_enabled():
        return 0
    storage.initialize(context.state)
    rows = context.state.rows("SELECT COUNT(*) AS n FROM fluid_heads")
    return max(0, int(rows[0]["n"]) - len(mine(context)))


def listed(names: list[str]) -> str:
    if len(names) < 2:
        return "".join(names) or "nothing"
    return f"{', '.join(names[:-1])} and {names[-1]}"


def kept_in(context: ServiceContext, kb_id: str) -> int:
    _, actor = fluid.builder_context(context)
    held = composed_storage.held(context, actor, kb_id)
    if held is None:
        return 0
    sources = owned_source_names(context.state, held, context.config.knowledge_base_id)
    found = context.state.rows(
        "SELECT COUNT(*) AS n FROM artifacts WHERE source_id = ANY(?::text[])", (sources,)
    )
    return int(found[0]["n"])


def remove(context: ServiceContext, kb_id: str) -> dict[str, Any]:
    require_permission("sources.manage")
    held = find(context, kb_id)
    if held is None:
        raise InvalidRequest(f"There is no virtual knowledge base {kb_id}")
    try:
        done = builder_models.remove(context, kb_id, held["revision"])
    except ValueError as exc:
        raise InvalidRequest(f"{kb_id} was not removed: {exc}") from exc
    _record(context, "knowledge_base.virtual_removed", kb_id, held["origins"])
    return {**held, "lifecycle": "purged", **done}


def combine(context: ServiceContext, name: str, bases: list[str]) -> dict[str, Any]:
    require_permission("sources.manage")
    if not bases:
        raise InvalidRequest("Say which knowledge bases it should read.")
    built = {one["id"] for one in mine(context)}
    items = [
        {"type": "ref", "id": one} if one in built else {"type": "leaf", "kb": one} for one in bases
    ]
    changes, expected = {name: {"type": "union", "items": items}}, {name: 0}
    try:
        service, actor = fluid.building_context(context)
        builder_models.check_names(context, changes, expected)
        plan = service.plan(actor, changes, expected, uuid.uuid4().hex)
        service.apply(actor, plan, service.preview(actor, plan)["token"])
    except ValueError as exc:
        raise InvalidRequest(f"{name} was not made: {exc}") from exc
    _record(context, "knowledge_base.virtual_made", name, bases)
    return find(context, name) or _entry(name, 1, changes[name])


def _record(context: ServiceContext, what: str, kb_id: str, origins: list[str]) -> None:
    from pheasant.services import audit

    audit.record(
        context.state,
        what,
        "knowledge_base",
        kb_id,
        knowledge_base=context.config.knowledge_base_id,
        details={"reads": json.loads(json.dumps(origins))},
    )


def _telling(said: str) -> list[str]:
    words = _WORDS.findall(said.lower())
    return [one for one in words if one not in _GENERIC] or words


def _alike(one: str, other: str) -> bool:
    short, long = sorted((one, other), key=len)
    if len(short) >= 3 and long.startswith(short):
        return True
    return SequenceMatcher(None, one, other).ratio() >= ALIKE


def nearest(said: str, bases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    wanted = _telling(said)
    found = []
    for one in bases:
        for name in {str(one["id"]), str(one["name"])}:
            held = _telling(name)
            if (
                wanted
                and all(any(_alike(a, b) for b in held) for a in wanted)
                and all(any(_alike(a, b) for a in wanted) for b in held)
            ):
                found.append(one)
                break
    return found
