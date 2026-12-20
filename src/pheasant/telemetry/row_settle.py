from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


KINDS = (
    "question",
    "search",
    "action",
    "read",
    "poll",
    "admin_read",
    "internal",
    "unmapped",
)


def settle(event: Any, row_usage: Any) -> None:
    try:
        event.attributes.setdefault("channel", str(event.modality))
        if row_usage is not None and row_usage.answers:
            counted = "question"
        elif row_usage is not None and row_usage.searches:
            counted = "search"
        else:
            counted = str(event.attributes.get("kind") or "")
            if counted in ("question", "search"):
                counted = "action"
        if counted:
            event.attributes["counted_as"] = counted
        summary = row_usage.summary() if row_usage is not None else {}
        if summary:
            event.attributes["models"] = summary["models"]
            event.attributes["usage"] = summary["tokens"]
            event.attributes["cost"] = summary["cost"]
    except Exception:  # noqa: BLE001 - observation must never fail a call
        logger.debug("could not settle an interaction row", exc_info=True)
