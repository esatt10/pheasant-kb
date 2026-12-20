from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def get(state: Any, source_name: str) -> dict[str, Any] | None:
    found = state.rows(
        "SELECT source_name, owner, assigned_by, assigned_at FROM source_owners "
        "WHERE source_name=?",
        (source_name,),
    )
    return dict(found[0]) if found else None


def owners(state: Any, names: list[str]) -> dict[str, str]:
    if not names:
        return {}
    marks = ",".join("?" for _ in names)
    found = state.rows(
        f"SELECT source_name, owner FROM source_owners WHERE source_name IN ({marks})",
        tuple(names),
    )
    return {str(row["source_name"]): str(row["owner"]) for row in found}


def claim(state: Any, source_name: str) -> None:
    from pheasant.security.identity import current_identity

    identity = current_identity()
    if identity is None or not identity.is_person or not identity.principal:
        return
    state.execute(
        "INSERT INTO source_owners(source_name, owner, assigned_by, assigned_at) "
        "VALUES(?,?,?,?) ON CONFLICT(source_name) DO NOTHING",
        (source_name, identity.principal, identity.principal, _now()),
    )


def assign(state: Any, source_name: str, owner: str | None, assigned_by: str | None) -> None:
    if not owner:
        state.execute("DELETE FROM source_owners WHERE source_name=?", (source_name,))
        return
    state.execute(
        "INSERT INTO source_owners(source_name, owner, assigned_by, assigned_at) VALUES(?,?,?,?) "
        "ON CONFLICT(source_name) DO UPDATE SET owner=excluded.owner, "
        "assigned_by=excluded.assigned_by, assigned_at=excluded.assigned_at",
        (source_name, owner, assigned_by, _now()),
    )
