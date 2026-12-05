"""Rows for work that outlives the call that started it: jobs and streams.

A tool that starts a job returns at once, and its own row is handed to the
buffer milliseconds later -- long before the job has asked anything, called a
model or produced an answer. The job thread copied the call's context
(``security.authorization.background_target``), so without a row of its own
everything it reported landed on the handed-over request row and was
discarded: an MCP ``compose_artifact`` left no question, no answer, no
models, no tokens. So the work gets its own row, a child of the call's span
in the call's trace (:func:`job_child`), and runs inside it
(:func:`observing`, :func:`observed_job`).

The request path still does only its one bounded append: a child is built in
memory and handed to the buffer when the work ends.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from pheasant.telemetry import usage as _metering
from pheasant.telemetry.interactions import (
    _CURRENT_EVENT,
    _CURRENT_TRACE,
    InteractionBuffer,
    InteractionEvent,
    child_event,
    current_event,
    process_buffer,
)
from pheasant.telemetry.row_settle import settle

logger = logging.getLogger(__name__)

#: Characters of free text an ``action`` or job attribute keeps.
MAX_ATTRIBUTE_TEXT = 280
#: What a job's status is when it did not succeed, for its row's ``status``.
FAILED = frozenset({"failed", "error", "cancelled", "interrupted"})


@contextmanager
def observing(
    event: InteractionEvent, buffer: InteractionBuffer | None = None, *, record: bool = True
) -> Iterator[InteractionEvent]:
    """Run a block as ``event``'s call, then hand ``event`` to the buffer.

    For a row that is not a request: a job a tool started, a streamed answer,
    a diagram drawn after it. Inside the block, ``current_event()`` is this
    row, so ``annotate_answer`` and ``annotate_current`` write to it rather
    than to the request that started the work (already handed over by then);
    the trace is its own span, so a hop it makes names it as the parent; the
    meter's channel is the row's surface; and what it counted, called and
    spent is settled onto it (:func:`settle`). An exception marks it ``error``
    with the exception's class and message, and is re-raised unchanged.
    """

    ticked = time.perf_counter()
    trace_token = _CURRENT_TRACE.set((event.trace_id, event.span_id))
    event_token = _CURRENT_EVENT.set(event)
    usage_cm = _metering.row_usage(event.modality)
    row_usage = usage_cm.__enter__()
    try:
        yield event
    except Exception as exc:
        event.status = "error"
        event.attributes.setdefault("error", f"{type(exc).__name__}: {str(exc)[:280]}")
        raise
    finally:
        if event.duration_ms is None:
            event.duration_ms = round((time.perf_counter() - ticked) * 1000.0, 3)
        usage_cm.__exit__(None, None, None)
        settle(event, row_usage)
        _CURRENT_EVENT.reset(event_token)
        _CURRENT_TRACE.reset(trace_token)
        event.handed_over = True
        target = buffer if buffer is not None else process_buffer()
        if record and target is not None:
            target.record(event)


def job_child(
    operation: str,
    *,
    job_id: str | None,
    query_text: str | None = None,
    attributes: dict[str, Any] | None = None,
) -> InteractionEvent | None:
    """A row for a job, built while the call that starts it is still open.

    Puts ``job_id`` on the call's own row (still writable here) and returns a
    child in its trace, or ``None`` when nothing is observing. Call it on the
    request's thread, before the job thread starts.
    """

    parent = current_event()
    if parent is None or getattr(parent, "handed_over", False):
        return None
    if job_id:
        parent.attributes["job_id"] = str(job_id)
    if process_buffer() is None:
        return None
    child = child_event(parent, operation)
    child.attributes["kind"] = "action"
    if job_id:
        child.attributes["job_id"] = str(job_id)
    if query_text:
        child.query_text = str(query_text)
    for key, value in (attributes or {}).items():
        if value not in (None, "", [], {}):
            child.attributes[key] = value
    return child


def observed_job(
    fn: Callable[..., Any],
    child: InteractionEvent | None,
    *,
    jobs: Any = None,
    job_id: str | None = None,
    finish: Callable[[InteractionEvent, dict[str, Any]], None] | None = None,
) -> Callable[..., Any]:
    """``fn`` run inside ``child``'s row; ``fn`` itself when there is no row.

    A job usually catches its own failure and records it on the job, so when
    ``jobs`` is given the job's final status is read back: a failed job is an
    ``error`` row carrying the job's error, and ``finish`` may copy what the
    job produced (its summary, the artifact it saved) onto the row.
    """

    if child is None:
        return fn

    def run(*args: Any, **kwargs: Any) -> Any:
        with observing(child):
            result = fn(*args, **kwargs)
            if jobs is not None and job_id:
                _from_job(child, jobs, job_id, finish)
            return result

    return run


def job_target(
    fn: Callable[..., Any],
    operation: str,
    *,
    jobs: Any,
    job_id: str,
    query_text: str | None = None,
    attributes: dict[str, Any] | None = None,
) -> Callable[..., Any]:
    """:func:`job_child` and :func:`observed_job` in one: the target to start.

    Call it on the request's thread, then hand the result to
    ``background_target`` and a thread.
    """

    child = job_child(operation, job_id=job_id, query_text=query_text, attributes=attributes)
    return observed_job(fn, child, jobs=jobs, job_id=job_id)


def _from_job(
    child: InteractionEvent,
    jobs: Any,
    job_id: str,
    finish: Callable[[InteractionEvent, dict[str, Any]], None] | None,
) -> None:
    try:
        job = jobs.get(job_id) or {}
    except Exception:  # noqa: BLE001 - observation must never fail a job
        return
    status = str(job.get("status") or "")
    if status:
        child.attributes["job_status"] = status
    if status in FAILED:
        child.status = "error"
        if job.get("error"):
            child.attributes["error"] = str(job["error"])[:MAX_ATTRIBUTE_TEXT]
    result = job.get("result")
    if isinstance(result, dict):
        _result_onto(child, result)
    if finish is not None:
        try:
            finish(child, job)
        except Exception:  # noqa: BLE001
            logger.debug("could not copy a job's result onto its row", exc_info=True)


def _result_onto(child: InteractionEvent, result: dict[str, Any]) -> None:
    """What a finished job produced, as its row says it.

    The answer text is the job's summary (or answer), capped and redacted by
    the buffer like every row's; the artifact it saved, what a revision
    dropped and what it could not cover are attributes, bounded.
    """

    text = result.get("summary") or result.get("answer")
    if isinstance(text, str) and text and not child.answer_text:
        child.answer_text = text
    artifact = result.get("artifact_id") or (result.get("artifact") or {}).get("id")
    if artifact:
        child.attributes["artifact_id"] = str(artifact)
    dropped = result.get("dropped_from_previous")
    if isinstance(dropped, list):
        child.attributes["dropped_from_previous"] = [str(item) for item in dropped[:50]]
    gaps = result.get("not_covered")
    if isinstance(gaps, str) and gaps:
        child.attributes["not_covered"] = gaps[:MAX_ATTRIBUTE_TEXT]
