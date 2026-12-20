from __future__ import annotations

import logging
from typing import Any

from pheasant.artifacts.normalize import acl_class_for, normalized_digest
from pheasant.artifacts.store import MemoryRecord


def artifact_id_for(source_name: str, record: MemoryRecord) -> str:
    return f"file:{source_name}:{record.scope}/{record.record_id}.md:branch=none"


def effective_valid_until(
    record: MemoryRecord,
    superseded_at: dict[str, str],
) -> str | None:
    ends = [value for value in (record.valid_until, superseded_at.get(record.record_id)) if value]
    return min(ends) if ends else None


def supersession_index(records: list[MemoryRecord]) -> dict[str, str]:
    out: dict[str, str] = {}
    for record in records:
        target = record.supersedes
        if not target or not record.asserted_at:
            continue
        previous = out.get(target)
        if previous is None or record.asserted_at < previous:
            out[target] = record.asserted_at
    return out


def project(source_name: str, records: list[MemoryRecord]) -> list[dict[str, object]]:
    superseded_at = supersession_index(records)
    rows = [
        {
            "record_id": record.record_id,
            "artifact_id": artifact_id_for(source_name, record),
            "source_id": source_name,
            "scope": record.scope,
            "subject": record.subject,
            "kind": record.kind,
            "asserted_at": record.asserted_at,
            "valid_from": record.valid_from or record.asserted_at,
            "valid_until": effective_valid_until(record, superseded_at),
            "supersedes": record.supersedes,
            "tags": ", ".join(record.tags) if record.tags else None,
            "written_by": record.written_by,
            "canon_key": normalized_digest(
                scope=record.scope,
                subject=record.subject,
                kind=record.kind,
                acl_class=acl_class_for(record.scope, record.written_by),
                text=record.text,
            ),
            "schema_version": record.schema_version,
        }
        for record in records
    ]
    rows.sort(key=lambda row: str(row["record_id"]))
    return rows


def refresh(state: Any, kb_id: str, source: Any) -> None:
    if str(source.type) not in {"memory", "artifact"}:
        return
    from pheasant.artifacts.store import ArtifactRecordStore
    from pheasant.artifacts.versioning import capture_records

    try:
        records = ArtifactRecordStore(source.path).list_records()
        state.replace_memory_records(source.name, project(source.name, records))
        capture_records(state, kb_id, source.name, records)
    except Exception:
        logging.getLogger(__name__).warning(
            "artifact projection failed for %s; keeping the previous rows",
            source.name,
            exc_info=True,
        )
