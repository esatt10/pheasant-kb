"""One row of the region's audit trail, written below the service layer.

``services/audit.py`` is where a request's change is recorded: it reads the
verified identity and the usage channel and calls :func:`append`. A layer
that cannot import services (``security/offboarding.py``, which withdraws a
person's access on the identity provider's word during the scheduler beat)
calls :func:`append` itself and names its own actor. The table is
append-only in the database (``persistence/team_schema.protect``); nothing
here updates or deletes a row.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger("pheasant.services.audit")


def append(
    state: Any,
    *,
    action: str,
    entity_type: str,
    entity_id: str | None,
    knowledge_base: str | None,
    details: dict[str, Any] | None,
    actor: str,
    method: str,
    via: str,
) -> str | None:
    """Insert one event. Returns its id, or ``None`` when the row was refused.

    Best-effort: the change it describes already happened, and a database that
    refuses the row is logged loudly rather than turned into a failure that
    left the change in place.
    """

    created = datetime.now(UTC).isoformat(timespec="microseconds")
    event_id = f"{created}-{uuid.uuid4().hex[:12]}"
    try:
        state.execute(
            "INSERT INTO audit_events(id, created_at, actor, auth_method, via, action, "
            "entity_type, entity_id, knowledge_base, details_json) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                event_id,
                created,
                actor,
                method,
                via,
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
