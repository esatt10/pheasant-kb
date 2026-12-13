"""The region-wide audit trail: who changed what, from which surface.

One function writes (:func:`record`): one insert, no read of earlier rows, the
actor taken from the verified identity and the surface from the usage channel
(`telemetry/surface.py`), so an agent's change is attributed to its own
credential and to ``mcp``. The table is append-only in the database
(`persistence/team_schema.protect`); nothing here updates or deletes a row.

Reading it is an Admin's (``security.manage``): :func:`list_events` pages by
time with filters, :func:`export_events` writes CSV or JSON lines. An
extension reads its own slice by passing ``action_prefix`` (``harness.``).

Recording is best-effort: the change it describes already happened, and a
database that refuses the row is logged loudly rather than turned into a
failed request that left the change in place.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from pheasant.security.authorization import require_permission
from pheasant.security.identity import current_identity
from pheasant.services.errors import InvalidRequest

logger = logging.getLogger(__name__)

#: What one page and one export hold at most.
PAGE_LIMIT = 500
EXPORT_LIMIT = 50_000
FORMATS = ("csv", "jsonl")
_COLUMNS = (
    "id",
    "created_at",
    "actor",
    "auth_method",
    "via",
    "action",
    "entity_type",
    "entity_id",
    "knowledge_base",
    "details",
)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def record(
    state: Any,
    action: str,
    entity_type: str,
    entity_id: str | None = None,
    *,
    knowledge_base: str | None = None,
    details: dict[str, Any] | None = None,
    actor: str | None = None,
) -> str | None:
    """Append one event. Returns its id, or ``None`` when the row was refused."""

    from pheasant.telemetry.usage import current_channel

    identity = current_identity()
    who = actor or (identity.principal if identity is not None else None) or "local"
    method = identity.method if identity is not None else "local"
    created = _now()
    event_id = f"{created}-{uuid.uuid4().hex[:12]}"
    try:
        state.execute(
            "INSERT INTO audit_events(id, created_at, actor, auth_method, via, action, "
            "entity_type, entity_id, knowledge_base, details_json) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                event_id,
                created,
                who,
                method,
                current_channel(),
                action,
                entity_type,
                entity_id,
                knowledge_base,
                json.dumps(details or {}, sort_keys=True, default=str),
            ),
        )
    except Exception:  # noqa: BLE001 -- the change already happened; say so loudly
        logger.warning(
            "audit event %s on %s %s was not recorded",
            action,
            entity_type,
            entity_id,
            exc_info=True,
        )
        return None
    return event_id


def _where(filters: dict[str, Any]) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    for column in ("actor", "action", "entity_type", "entity_id", "knowledge_base", "via"):
        value = filters.get(column)
        if value:
            clauses.append(f"{column}=?")
            params.append(str(value))
    if filters.get("action_prefix"):
        clauses.append("substr(action, 1, ?) = ?")
        prefix = str(filters["action_prefix"])
        params.extend([len(prefix), prefix])
    if filters.get("since"):
        clauses.append("created_at >= ?")
        params.append(str(filters["since"]))
    if filters.get("until"):
        clauses.append("created_at < ?")
        params.append(str(filters["until"]))
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def _decode(row: Any) -> dict[str, Any]:
    event = dict(row)
    event["details"] = json.loads(event.pop("details_json", None) or "{}")
    return event


def _select(state: Any, filters: dict[str, Any], limit: int, before: str | None) -> list[dict]:
    where, params = _where(filters)
    if before:
        where += (" AND " if where else " WHERE ") + "id < ?"
        params.append(before)
    found = state.rows(
        "SELECT id, created_at, actor, auth_method, via, action, entity_type, entity_id, "
        f"knowledge_base, details_json FROM audit_events{where} ORDER BY id DESC LIMIT ?",
        (*params, limit),
    )
    return [_decode(row) for row in found]


def list_events(
    state: Any, *, limit: int = 100, before: str | None = None, **filters: Any
) -> dict[str, Any]:
    """A page of events, newest first. ``before`` is the previous page's ``next``."""

    require_permission("security.manage")
    size = max(1, min(int(limit or 100), PAGE_LIMIT))
    events = _select(state, filters, size + 1, before)
    more = len(events) > size
    events = events[:size]
    return {
        "events": events,
        "count": len(events),
        "next": events[-1]["id"] if more and events else None,
        "filters": {key: value for key, value in filters.items() if value},
    }


def export_events(state: Any, *, format: str = "csv", **filters: Any) -> dict[str, Any]:
    """Every matching event (newest first, at most ``EXPORT_LIMIT``) as one file."""

    require_permission("security.manage")
    if format not in FORMATS:
        raise InvalidRequest(f"format must be one of {', '.join(FORMATS)}")
    events = _select(state, filters, EXPORT_LIMIT + 1, None)
    truncated = len(events) > EXPORT_LIMIT
    events = events[:EXPORT_LIMIT]
    if format == "jsonl":
        body = "".join(json.dumps(event, sort_keys=True, default=str) + "\n" for event in events)
        media = "application/x-ndjson"
    else:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(_COLUMNS)
        for event in events:
            row = [event.get(column) for column in _COLUMNS[:-1]]
            writer.writerow([*row, json.dumps(event["details"], sort_keys=True, default=str)])
        body = buffer.getvalue()
        media = "text/csv"
    return {
        "format": format,
        "media_type": media,
        "filename": f"audit-events.{format}",
        "events": len(events),
        "truncated": truncated,
        "content": body,
    }


def source_event(
    state: Any,
    source_id: str | None,
    action: str,
    details: dict[str, Any] | None = None,
    *,
    actor: str | None = None,
    transport: str | None = None,
    client_id: str | None = None,
    created_at: str | None = None,
) -> None:
    """A change to a source: its own history row and the region-wide event.

    Replaces three copies that numbered a row by counting the source's earlier
    rows (a read of up to 10,000 per write); the id is random now.
    """

    from pheasant.ingestion.pipeline import utc_now

    identity = current_identity()
    who = (identity.principal if identity is not None else None) or actor
    state.append_source_audit_event(
        f"audit:{uuid.uuid4().hex}",
        source_id,
        action,
        who,
        transport,
        client_id,
        created_at or utc_now(),
        details,
    )
    record(state, f"source.{action}", "source", source_id, details=details, actor=who)
