"""Retrieval quality for one knowledge base: where it stands, and starting a batch.

The Quality page used to answer one question badly: it asked for the
configured knowledge base's latest report and, finding none, showed an error.
That was true of every pooled knowledge base (their questions were filed under
the configured one, and their batches replayed every source in the region) and
of every region that had not yet collected enough questions, which is every new
one. A person could not tell "off" from "not enough questions yet" from
"running" from "broken".

So the status is one of a few states, each with the reason and the next step:

``off``
    The evaluation plane is off for the region and no batch was ever run.
``collecting``
    Not enough answered questions in this knowledge base yet; says how many of
    how many.
``due``
    Enough questions, no report yet: a batch can run now.
``queued``
    A batch was asked for and has not started.
``running``
    A batch is in flight, with its progress.
``interrupted``
    The last batch stopped without finishing; running again resumes it.
``ready``
    A report exists.

The counts come from the interaction ledger rows tagged with the knowledge
base (``evaluation/scope.py``), which is what a batch would draw its cohorts
from. Reading them is a scan of a window of the ledger, so it is cached for a
little while per knowledge base: the page polls this.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.services import ServiceContext

#: How long one knowledge base's question count is reused while the page polls.
COUNT_TTL_SECONDS = 30.0

_COUNTS: dict[tuple[int, str, str], tuple[float, int]] = {}
_LOCK = threading.Lock()


def _since(days: int) -> str:
    then = datetime.now(UTC) - timedelta(days=max(1, int(days)))
    return then.isoformat(timespec="seconds").replace("+00:00", "Z")


def question_count(context: ServiceContext, kb_id: str) -> tuple[int, int]:
    """(answered questions in the lookback window, the number a batch needs)."""

    from pheasant.evaluation import scope as evaluation_scope

    settings = context.config.evaluation
    needed = int(settings.proof.minimum_eligible_queries)
    since = _since(int(settings.cohorts.rolling_lookback_days))
    # Keyed by the store too: a process can hold more than one region (tests do).
    key = (id(context.state), kb_id, since[:13])
    now = time.monotonic()
    with _LOCK:
        cached = _COUNTS.get(key)
    if cached is not None and now - cached[0] < COUNT_TTL_SECONDS:
        return cached[1], needed
    scope = evaluation_scope.scope_for(context.state, kb_id, context.config.knowledge_base_id)
    count = evaluation_scope.count_questions(context.state, scope, since=since)
    with _LOCK:
        _COUNTS[key] = (now, count)
    return count, needed


def forget_counts() -> None:
    """Drop the cached counts, so the next status reads the ledger."""

    with _LOCK:
        _COUNTS.clear()


def status(
    context: ServiceContext, knowledge_base: str | None = None, run: str | None = None
) -> dict[str, Any]:
    """The batch's progress, plus where this knowledge base stands and what to do next."""

    import pheasant.evaluation as evaluation
    from pheasant.evaluation import store as evaluation_store

    kb_id = context.knowledge_base(knowledge_base)
    settings = context.config.evaluation
    state = context.state
    payload = evaluation.progress(state, kb_id, run)
    payload["knowledge_base"] = kb_id
    payload["enabled"] = bool(settings.enabled)
    payload["promotion_enabled"] = bool(settings.promotion.enabled)
    payload["auto_trigger"] = bool(settings.on_material_snapshot)
    questions, needed = question_count(context, kb_id)
    payload["questions"] = questions
    payload["needed"] = needed
    try:
        request = evaluation_store.pending_request(state, kb_id)
    except Exception:  # noqa: BLE001 - a region migrated before the table: no requests
        request = None
    payload["request"] = request
    has_report = evaluation.latest_report(state, kb_id) is not None
    phase = str(payload.get("status") or "none")
    payload.update(_standing(phase, has_report, request, questions, needed, settings, payload))
    return payload


def _standing(
    phase: str,
    has_report: bool,
    request: dict[str, Any] | None,
    questions: int,
    needed: int,
    settings: Any,
    progress: dict[str, Any],
) -> dict[str, Any]:
    if phase == "running":
        done, total = progress.get("completed_units") or 0, progress.get("total_units") or 0
        reason = "A batch is running."
        if total:
            reason = f"A batch is running ({done} of {total} steps)."
        return {"state": "running", "reason": reason, "next_step": "Wait for it to finish."}
    if request is not None:
        if request.get("attempts", 0) >= 3 and request.get("last_error"):
            return {
                "state": "failed",
                "reason": f"The batch asked for failed three times: {request['last_error']}",
                "next_step": "Run it again once the cause is fixed.",
            }
        return {
            "state": "queued",
            "reason": "A batch was asked for and has not started yet.",
            "next_step": "It starts on its own; nothing is needed from you.",
        }
    if phase == "interrupted":
        return {
            "state": "interrupted",
            "reason": "The last batch stopped before it finished.",
            "next_step": "Run it again; it carries on from where it stopped.",
        }
    if has_report:
        return {
            "state": "ready",
            "reason": f"Measured from {questions} answered questions in this knowledge base.",
            "next_step": "Run again after the sources change to see the effect.",
        }
    if not settings.enabled:
        return {
            "state": "off",
            "reason": "Retrieval quality is off for this workspace.",
            "next_step": (
                "An Admin turns it on (evaluation.enabled), or you can run one batch now."
            ),
        }
    if questions < needed:
        return {
            "state": "collecting",
            "reason": (
                f"{questions} of {needed} answered questions in this knowledge base so far."
            ),
            "next_step": "Ask questions here; a batch can run once there are enough.",
        }
    return {
        "state": "due",
        "reason": f"{questions} answered questions are ready to measure.",
        "next_step": "Run a batch now.",
    }


def start(
    context: ServiceContext,
    knowledge_base: str | None = None,
    *,
    mode: str = "current_state",
    as_of: str | None = None,
    force: bool = False,
    requested_by: str | None = None,
) -> str:
    """Record that a batch was asked for, and say for which knowledge base.

    The caller starts the run at once; this row is what lets the scheduler
    finish it if that process stops (``store.request_run``).
    """

    from pheasant.evaluation import store as evaluation_store
    from pheasant.evaluation.contracts import utc_now

    kb_id = context.knowledge_base(knowledge_base)
    evaluation_store.request_run(
        context.state,
        kb_id,
        now=utc_now(),
        mode=mode,
        as_of=as_of,
        force=force,
        requested_by=requested_by,
    )
    return kb_id
