from __future__ import annotations

import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

OWN_COMMANDS = frozenset({"draft"})


def answer(
    keyword: str,
    text: str,
    *,
    run: Any,
    report: Any,
) -> tuple[Any, dict[str, Any] | None]:
    from pheasant.assistant.workflows import WorkflowResult, WorkflowStep

    started = time.perf_counter()
    payload: dict[str, Any] | None = None
    if run is None:
        reply = f"`@{keyword}` is not available here."
    else:
        try:
            result = dict(run(keyword, text) or {})
        except ValueError as exc:
            reply = f"`@{keyword}` did not start: {exc}"
        except Exception as exc:  # noqa: BLE001 - one answer, not the chat
            logger.warning("chat keyword @%s failed", keyword, exc_info=True)
            reply = f"`@{keyword}` failed: {type(exc).__name__}. Nothing was started."
        else:
            reply = str(result.pop("text", "") or f"`@{keyword}` finished.")
            payload = {"keyword": f"@{keyword}", **result}
    own = keyword in OWN_COMMANDS
    step = WorkflowStep(
        name=keyword if own else "extension",
        detail=f"@{keyword}: handled by pheasant"
        if own
        else f"@{keyword}: answered by its extension, no model",
        duration_seconds=time.perf_counter() - started,
    )
    report(step)
    return (
        WorkflowResult(
            answer=reply,
            mode="extension",
            search_mode="none",
            counts={"intent": "extension", "depth": "short"},
            steps=[step],
            workflow="extension",
            route={
                "intent": "extension",
                "depth": "short",
                "why": {
                    "intent": f"@{keyword} is answered by "
                    + ("pheasant itself" if own else "an installed extension"),
                    "depth": "a confirmation",
                },
                "decided_by": {"intent": "keyword", "depth": "keyword"},
            },
        ),
        payload,
    )
