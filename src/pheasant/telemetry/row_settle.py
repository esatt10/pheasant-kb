"""Closing a ledger row: its channel, what it counted as, its models and cost.

Kept apart from ``telemetry/interactions.py`` (which calls it when a row ends)
so the row's arithmetic has one home that both the request path and the job
and stream rows (``telemetry/job_rows.py``) share.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


#: What a row was, for the drill-down's views and the meter's reconciliation:
#: ``question`` and ``search`` are measured (the meter counted an answer or a
#: search inside this row's call), the rest are declared by the transport's
#: route or tool table (`api/observation_map.py`, `mcp_server/server.py`).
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
    """Close a row: its channel, what it counted as, its models and cost.

    ``counted_as`` is ``question`` exactly when the meter counted an answer
    inside this row's call, and ``search`` when it counted a search: one
    definition of each for the ledger and the totals, so a window's question
    rows per channel equal its metered questions per channel. Otherwise it is
    what the transport declared (``attributes.kind``).
    """

    try:
        event.attributes.setdefault("channel", str(event.modality))
        if row_usage is not None and row_usage.answers:
            counted = "question"
        elif row_usage is not None and row_usage.searches:
            counted = "search"
        else:
            counted = str(event.attributes.get("kind") or "")
            if counted in ("question", "search"):
                # Declared a question but none was answered here (a refusal,
                # or a tool that handed the work to a job): the call itself
                # was an action, and the job's row is the question.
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
