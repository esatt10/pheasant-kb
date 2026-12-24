from __future__ import annotations

from typing import Any

from pheasant.security.identity import current_identity


def name_taken(context: Any, kb_id: str) -> bool:
    from pheasant.services import fluid_cut

    if kb_id in (context.config.knowledge_base_id, context.config.knowledge_base_alias):
        return True
    held = context.state.rows("SELECT 1 FROM knowledge_bases WHERE id=?", (kb_id,))
    held = held or context.state.rows("SELECT 1 FROM served_links WHERE name=?", (kb_id,))
    return bool(held) or fluid_cut.known_virtual_kb(context.state, kb_id)


def impact(context: Any, conn: Any, kb_id: str, shared_owner: str | None = None) -> dict[str, Any]:
    from pheasant.services.served_grants import served_elsewhere

    found = _impact(conn, kb_id, shared_owner)
    served = served_elsewhere(context.state, kb_id)
    return {**found, "has_dependents": found["has_dependents"] or bool(served), "served_to": served}


def refuse_unacknowledged(context: Any, conn: Any, kb_id: str) -> None:
    from pheasant.services.kb_errors import DependentsAcknowledgementRequired

    if impact(context, conn, kb_id)["has_dependents"]:
        raise DependentsAcknowledgementRequired()


def _impact(conn, kb_id, shared_owner=None):
    import json

    rows = conn.execute("SELECT owner,id,revision,expression FROM fluid_heads").fetchall()
    heads: dict[str, dict[str, tuple[int, Any]]] = {}
    for row in rows:
        heads.setdefault(row[0], {})[row[1]] = (int(row[2]), json.loads(row[3]))

    def references(expr: Any, owned: dict, visited: set[str]) -> bool:
        if isinstance(expr, list):
            return any(references(child, owned, visited) for child in expr)
        if not isinstance(expr, dict):
            return False
        if expr.get("type") == "leaf" and expr.get("kb") == kb_id:
            return True
        if expr.get("type") == "ref":
            name = expr.get("id")
            if isinstance(name, str) and name not in visited and name in owned:
                return references(owned[name][1], owned, visited | {name})
        return any(references(value, owned, visited) for value in expr.values())

    identity = current_identity()
    mine = []
    other = False
    for owner, owned in heads.items():
        try:
            actor = json.loads(owner)
            own = owner == shared_owner or bool(
                identity
                and identity.is_person
                and isinstance(actor, list)
                and len(actor) == 4
                and actor[0] == identity.tenant_id
                and actor[1] == identity.principal.lower()
            )
        except (ValueError, TypeError):
            own = False
        for name, (revision, expr) in owned.items():
            if references(expr, owned, {name}):
                if own:
                    mine.append({"id": name, "revision": revision})
                else:
                    other = True
    mine.sort(key=lambda item: (item["id"], item["revision"]))
    return {
        "knowledge_base": kb_id,
        "has_dependents": bool(mine or other),
        "dependents": mine,
        "other_dependents": other,
    }
