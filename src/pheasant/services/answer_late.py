from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextvars import copy_context
from typing import Any

from pheasant import stage_clock
from pheasant.assistant import after_answer
from pheasant.persistence import answer_checks
from pheasant.request_budget import activate
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext
from pheasant.services.answer_errors import UnknownAnswerCheck

logger = logging.getLogger(__name__)

WORKERS = 4
STALE_SECONDS = 180.0
MOST_WAIT_SECONDS = 20.0
POLL_SECONDS = 0.2
RUNNING, DONE, FAILED, INTERRUPTED = "running", "done", "failed", "interrupted"

_POOL: ThreadPoolExecutor | None = None
_POOL_LOCK = threading.Lock()
_GOING: set[Future[Any]] = set()


def _pool() -> ThreadPoolExecutor:
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = ThreadPoolExecutor(WORKERS, thread_name_prefix="pheasant-answer-checks")
        return _POOL


def background(run: Any) -> Future[Any]:
    def unhurried() -> Any:
        with activate(None), stage_clock.unclocked():
            return run()

    submitted = _pool().submit(copy_context().run, unhurried)
    with _POOL_LOCK:
        _GOING.add(submitted)
    submitted.add_done_callback(_ended)
    return submitted


def _ended(done: Future[Any]) -> None:
    with _POOL_LOCK:
        _GOING.discard(done)


def settle(seconds: float = 30.0) -> bool:
    with _POOL_LOCK:
        going = set(_GOING)
    return not wait(going, timeout=seconds).not_done


def owner() -> str:
    from pheasant.security.identity import current_identity

    held = current_identity()
    return held.principal.lower() if held is not None and held.principal else "shared-token"


def _told(run_id: str, names: list[str], status: str, found: dict[str, Any]) -> dict[str, Any]:
    return {"answer": run_id, "status": status, "checks": names, **found}


def start(context: ServiceContext, kb_id: str, payload: dict[str, Any]) -> None:
    after = after_answer.waiting()
    if after is None or not after.checks:
        return
    run_id = str((payload.get("receipt") or {}).get("run_id") or "")
    checks, after.checks = list(after.checks), []
    if not run_id:
        import uuid

        run_id = payload["receipt"]["run_id"] = uuid.uuid4().hex
    names, who = [name for name, _run in checks], owner()
    try:
        answer_checks.begin(context.state, run_id, kb_id, who, {"checks": names})
        kept = True
    except Exception:
        logger.warning("late checks of %s cannot be kept", run_id, exc_info=True)
        kept = False
    payload["late"] = {"answer": run_id, "status": RUNNING, "checks": names}

    def run() -> dict[str, Any]:
        began, found, status = time.perf_counter(), {}, DONE
        with stage_clock.clocked() as clock:
            for name, check in checks:
                try:
                    with stage_clock.stage(name):
                        found.update(check())
                except Exception:
                    logger.warning("late check %s of %s failed", name, run_id, exc_info=True)
                    status = FAILED
        found["seconds"] = round(time.perf_counter() - began, 3)
        found["timings"] = clock.report()
        told = _told(run_id, names, status, found)
        if kept:
            try:
                answer_checks.finish(context.state, run_id, who, status, told)
            except Exception:
                logger.warning("late checks of %s were not kept", run_id, exc_info=True)
        return told

    after.running = background(run)


def merged(answer: dict[str, Any], told: dict[str, Any]) -> dict[str, Any]:
    whole = {**answer, "late": told}
    if told.get("conflicts"):
        whole["conflicts"] = told["conflicts"]
    if told.get("steps"):
        whole["steps"] = [*(answer.get("steps") or []), *told["steps"]]
    if told.get("note"):
        whole["answer"] = f"{answer.get('answer') or ''}\n\n{told['note']}"
    return whole


def result(running: Future[dict[str, Any]] | None, seconds: float = 60.0) -> dict[str, Any] | None:
    if running is None:
        return None
    try:
        return running.result(timeout=seconds)
    except Exception:
        logger.info("late checks did not finish in time", exc_info=True)
        return None


def read(context: ServiceContext, run_id: str, wait_seconds: float = 0.0) -> dict[str, Any]:
    require_permission("knowledge.use")
    until = time.monotonic() + max(0.0, min(float(wait_seconds or 0.0), MOST_WAIT_SECONDS))
    while True:
        held = answer_checks.read(context.state, str(run_id or ""), owner())
        if held is None:
            raise UnknownAnswerCheck(run_id)
        found = held["result"]
        if held["status"] != RUNNING:
            return found
        names = list(found.get("checks") or [])
        if held["age_seconds"] > STALE_SECONDS:
            return _told(run_id, names, INTERRUPTED, {})
        if time.monotonic() >= until:
            return _told(run_id, names, RUNNING, {})
        time.sleep(POLL_SECONDS)
