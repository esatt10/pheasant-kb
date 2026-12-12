"""``@unwatch``: stop watching from the chat, with no model.

The chat's spelling of ``unwatch`` / ``DELETE /watches/{id}``, and the same
operation (``services.watches``), handed in by the service layer as
``unwatch`` so this module needs no transport. ``@unwatch`` alone stops
watching the previous question, ``@unwatch <words or id>`` a named one and
``@unwatch all`` every watch. ``@watch`` itself is an ordinary answer that the
service layer then keeps as a watched question, so it is not answered here.

A refusal is answered, not raised, as ``@remove`` answers one: the reader
fixes it by typing a better name.
"""

from __future__ import annotations

import time
from typing import Any


def answer(target: str, *, previous: str | None, unwatch: Any, report: Any):
    """A ``WorkflowResult`` saying what stopped being watched, and the payload."""

    from pheasant.assistant.workflows import WorkflowResult, WorkflowStep
    from pheasant.services.errors import ServiceError

    wanted = (target or "").strip() or (previous or "").strip()
    started = time.perf_counter()
    payload: dict[str, Any] | None = None
    if unwatch is None:
        text = "Watching is not available here."
    elif not wanted:
        text = (
            "Say what to stop watching: `@unwatch all`, `@unwatch <question>`, or "
            "`@unwatch` right after the question."
        )
    else:
        try:
            payload = unwatch(wanted)
            text = render(payload, wanted)
        except ServiceError as exc:
            text = f"Nothing changed: {exc}."
    step = WorkflowStep(
        name="unwatch",
        detail=f"@unwatch: {len((payload or {}).get('unwatched') or [])} watch(es), no model",
        duration_seconds=time.perf_counter() - started,
    )
    report(step)
    return (
        WorkflowResult(
            answer=text,
            mode="unwatch",
            search_mode="none",
            counts={"intent": "unwatch", "depth": "short"},
            steps=[step],
            workflow="unwatch",
            route={
                "intent": "unwatch",
                "depth": "short",
                "why": {"intent": "@unwatch ends a watch", "depth": "a confirmation"},
                "decided_by": {"intent": "keyword", "depth": "keyword"},
            },
        ),
        payload,
    )


def render(payload: dict[str, Any], wanted: str) -> str:
    ended = payload.get("unwatched") or []
    if not ended:
        return f"You were not watching {_named(wanted)}."
    if wanted.lower() == "all":
        return f"Stopped watching {len(ended)} question(s). Their answers are still kept."
    return f"Stopped watching {_named(wanted)}. The question and its answers are still kept."


def _named(wanted: str) -> str:
    return "anything" if wanted.lower() == "all" else f"“{wanted}”"
