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

MAX_ATTRIBUTE_TEXT = 280
FAILED = frozenset({"failed", "error", "cancelled", "interrupted"})


@contextmanager
def observing(
    event: InteractionEvent, buffer: InteractionBuffer | None = None, *, record: bool = True
) -> Iterator[InteractionEvent]:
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
