from __future__ import annotations

from collections.abc import Iterable
from typing import Any

KINDS = ("archived", "removed")


def add(
    state: Any,
    *,
    source_id: str,
    relative_path: str,
    artifact_id: str | None,
    kind: str,
    now: str,
    archived_by: str | None = None,
    acl: str | None = None,
) -> None:
    if kind not in KINDS:
        raise ValueError(f"unknown archive kind: {kind}")
    state.execute(
        """INSERT INTO archived_documents(
            source_id, relative_path, artifact_id, kind, archived_at, archived_by, acl
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(source_id, relative_path) DO UPDATE SET
            kind=excluded.kind,
            artifact_id=COALESCE(excluded.artifact_id, archived_documents.artifact_id),
            acl=COALESCE(excluded.acl, archived_documents.acl)""",
        (source_id, relative_path, artifact_id, kind, now, archived_by, acl),
    )


def remove(state: Any, source_id: str, relative_paths: Iterable[str]) -> None:
    for path in relative_paths:
        state.execute(
            "DELETE FROM archived_documents WHERE source_id=? AND relative_path=?",
            (source_id, path),
        )


def for_source(state: Any, source_id: str) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in state.rows(
            "SELECT * FROM archived_documents WHERE source_id=? ORDER BY relative_path",
            (source_id,),
        )
    ]


def everything(state: Any) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in state.rows("SELECT * FROM archived_documents ORDER BY source_id, relative_path")
    ]


__all__ = ["KINDS", "add", "everything", "for_source", "remove"]
