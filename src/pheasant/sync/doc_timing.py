from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from pheasant.persistence import workspace_scope
from pheasant.persistence.document_timings import build_row, record, stamp

logger = logging.getLogger(__name__)

_TASK: ContextVar[dict[str, Any] | None] = ContextVar("pheasant_task_timing", default=None)
_RUN: ContextVar[_Run | None] = ContextVar("pheasant_sync_timing", default=None)


class _Run:
    def __init__(self, timing: dict[str, Any]) -> None:
        self.timing = timing
        self.documents: list[tuple[str, str, str]] = []


@contextmanager
def for_task(task: Any) -> Iterator[None]:
    payload = getattr(task, "payload", None) or {}
    timing = dict(payload.get("_timing") or {})
    timing.setdefault("task_id", str(payload.get("_task_id") or getattr(task, "id", "") or ""))
    timing["mode"] = str(getattr(task, "mode", "") or "")
    token = _TASK.set(timing)
    try:
        yield
    finally:
        _TASK.reset(token)


@contextmanager
def recording(engine: Any, source_name: str, mode: str) -> Iterator[None]:
    if _RUN.get() is not None:
        yield
        return
    timing = dict(_TASK.get() or {})
    timing.setdefault("started_at", stamp())
    timing.setdefault("mode", mode)
    run = _Run(timing)
    token = _RUN.set(run)
    try:
        yield
    finally:
        _RUN.reset(token)
        if run.documents:
            _write(engine, source_name, run)


def committed(relative_path: str, prepared_at: str) -> None:
    run = _RUN.get()
    if run is not None:
        run.documents.append((relative_path, prepared_at, stamp()))


def _write(engine: Any, source_name: str, run: _Run) -> None:
    visible_at = stamp()
    try:
        kb_id = str(engine.config.knowledge_base_id)
        rows = [
            build_row(
                kb_id=kb_id,
                source_id=source_name,
                relative_path=path,
                timing=run.timing,
                prepared_at=prepared_at,
                committed_at=committed_at,
                visible_at=visible_at,
            )
            for path, prepared_at, committed_at in run.documents
        ]
        with workspace_scope.system():
            record(engine.state, rows)
    except Exception:  # noqa: BLE001 - telemetry never fails a sync
        logger.warning("Could not record document timings for %s", source_name, exc_info=True)
