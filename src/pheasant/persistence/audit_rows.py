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
