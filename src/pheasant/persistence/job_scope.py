from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from pheasant.persistence import workspace_scope


def owner_of(targets: Iterable[str], state: Any = None) -> str | None:
    if not workspace_scope.REGION.enforced:
        return None
    held = workspace_scope.accountable_workspace()
    if held not in {None, workspace_scope.OPERATOR}:
        return held
    names = [str(name) for name in targets if name]
    if not names or state is None:
        return workspace_scope.OPERATOR
    marks = ",".join("?" for _ in names)
    try:
        with workspace_scope.pool():
            rows = state.rows(
                f"SELECT DISTINCT pheasant_workspace_of_source(name) AS workspace "
                f"FROM sources WHERE name IN ({marks})",
                tuple(names),
            )
    except Exception:  # noqa: BLE001 - an owner that cannot be read is the operator's
        return workspace_scope.OPERATOR
    owners = {str(row["workspace"]) for row in rows if row["workspace"]}
    return owners.pop() if len(owners) == 1 else workspace_scope.OPERATOR


def reader() -> str | None:
    scope = workspace_scope.current()
    if not workspace_scope.REGION.enforced or scope == workspace_scope.ALL:
        return None
    return scope


def readable(record: dict[str, Any] | None) -> bool:
    mine = reader()
    return record is not None and (mine is None or record.get("workspace_id") == mine)
