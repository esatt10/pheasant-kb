from __future__ import annotations

from pathlib import Path
from typing import Any

from pheasant.persistence import approvals, workspace_scope
from pheasant.upkeep import items

DOCUMENT, SOURCE = "document", "source"


def _holds(state: Any, kind: str, target: str) -> list[dict[str, Any]]:
    with workspace_scope.pool():
        rows = state.rows(
            "SELECT * FROM held_removals WHERE state='held' AND kind=? "
            "AND (target=? OR substr(target, 1, ?)=?) AND file_item IS NULL ORDER BY until DESC",
            (kind, target, len(target) + 1, f"{target}/"),
        )
    return [dict(row) for row in rows]


def set_aside(state: Any, kind: str, target: str, path: Path, root: Path) -> bool:
    held = _holds(state, kind, target)
    if not held:
        return False
    first = held[0]
    item = items.set_aside(
        state,
        root=root,
        path=path,
        label=first["label"] if len(held) == 1 else target.partition("/")[2] or target,
        kb_id=first["kb_id"],
        until=first["until"],
        actor=first["principal"],
    )
    if item is None:
        return False
    for one in held:
        approvals.with_file(state, one["id"], item)
    return True
