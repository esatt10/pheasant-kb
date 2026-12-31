from __future__ import annotations

import json
from typing import Any

from pheasant.persistence import fluid as storage
from pheasant.registry.kb_names import KB_ID
from pheasant.services import ServiceContext, composed_storage, fluid, fluid_cut


def check_names(context: ServiceContext, changes: dict[str, Any], expected: dict[str, int]) -> None:
    config = context.config
    for name in changes:
        if expected.get(name) != 0:
            continue
        if not isinstance(name, str) or not KB_ID.match(name) or name.startswith("task--"):
            raise ValueError(
                f"{name!r} cannot name a knowledge base: use 3 to 48 lowercase letters, "
                "numbers and dashes"
            )
        if name in (config.knowledge_base_id, config.knowledge_base_alias) or fluid_cut.native_name(
            context.state, name
        ):
            raise ValueError(f"a knowledge base named {name!r} already exists")


def models(context: ServiceContext) -> dict[str, Any]:
    service, actor = fluid.builder_context(context)
    with service.state.backend.conn as conn:
        heads = service._heads(conn, actor)
    return {
        "models": [
            {"id": name, "revision": revision, "expression": expression}
            for name, (revision, expression) in sorted(heads.items())
        ],
        "shared": fluid.shared_builder_identity(),
    }


def _refers(expression: Any, name: str) -> bool:
    if isinstance(expression, list):
        return any(_refers(item, name) for item in expression)
    if not isinstance(expression, dict):
        return False
    if expression.get("type") == "ref" and expression.get("id") == name:
        return True
    return any(_refers(value, name) for value in expression.values())


def remove(context: ServiceContext, name: str, expected: int) -> dict[str, Any]:
    service, actor = fluid.building_context(context)
    with service.state.backend.conn as conn:
        storage.lock(conn, actor)
        heads = service._heads(conn, actor)
        if name not in heads:
            raise ValueError("composition unavailable")
        if heads[name][0] != expected:
            raise ValueError("revision conflict")
        users = sorted(
            other
            for other, (_, expression) in heads.items()
            if other != name and _refers(expression, name)
        )
        if users:
            raise ValueError(f"{', '.join(json.dumps(user) for user in users)} is built from it")
        conn.execute("DELETE FROM fluid_heads WHERE owner=? AND id=?", (actor, name))
        conn.execute(
            "DELETE FROM builder_canvases WHERE owner=? AND kind='built' AND kb=?", (actor, name)
        )
    removed = {"id": name, "removed": True}
    after = composed_storage.retire(context, actor, name)
    return {**removed, "storage_kept_until": after} if after else removed
