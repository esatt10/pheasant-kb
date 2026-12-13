"""``@web on`` / ``@web off`` / ``@web status``: the region's web research, from the chat.

The chat's spelling of ``PUT /research/settings`` and MCP
``configure_web_research``: the same operation (``services.web_research``),
handed in by the service layer as ``switch`` so this module needs no
transport. No search runs and no model is called. A refusal (a Reader asking to
change it) is answered, not raised, so the reader sees why nothing changed.
"""

from __future__ import annotations

import time
from typing import Any


def answer(word: str, *, switch: Any, report: Any):
    """A ``WorkflowResult`` saying what web research is now, and the payload."""

    from pheasant.assistant.workflows import WorkflowResult, WorkflowStep
    from pheasant.security.authorization import PermissionDenied
    from pheasant.services.errors import ServiceError

    started = time.perf_counter()
    payload: dict[str, Any] | None = None
    if switch is None:
        text = "Web research is not available here."
    else:
        try:
            payload = switch(word)
            text = render(payload, word)
        except PermissionDenied:
            text = "Nothing changed: only an Admin can switch web research for the region."
        except ServiceError as exc:
            text = f"Nothing changed: {exc}."
    step = WorkflowStep(
        name="web",
        detail=f"@web {word}: no search, no model",
        duration_seconds=time.perf_counter() - started,
    )
    report(step)
    return (
        WorkflowResult(
            answer=text,
            mode="web",
            search_mode="none",
            counts={"intent": "web", "depth": "short"},
            steps=[step],
            workflow="web",
            route={
                "intent": "web",
                "depth": "short",
                "why": {"intent": f"@web {word} sets web research", "depth": "a confirmation"},
                "decided_by": {"intent": "keyword", "depth": "keyword"},
            },
        ),
        payload,
    )


MODE_WORDS = {
    "off": "off: answers come from the knowledge base only",
    "fallback": "on: the web is read when the knowledge base cannot answer",
    "always": "on for every answer: the web is read beside the knowledge base",
}


def render(payload: dict[str, Any], word: str) -> str:
    settings = payload.get("settings") or {}
    mode = str(settings.get("mode") or "off")
    said = MODE_WORDS.get(mode, mode)
    lines = [f"Web research is {said}."] if word == "status" else [f"Web research is now {said}."]
    if mode != "off" and not payload.get("connected"):
        lines.append(
            "No web search service is connected yet, so answers will say so until one is "
            "(PHEASANT_WEB_SEARCH_URL, pointing at a SearXNG instance)."
        )
    if mode != "off" and settings.get("keep"):
        lines.append(f"Pages that help an answer are kept in the {payload.get('source')} source.")
    lines.append("`@web` or `@noweb` before a question changes it for that answer only.")
    return " ".join(lines)
