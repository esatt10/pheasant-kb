from __future__ import annotations

import logging
import threading
from typing import Any

from pheasant.persistence import pg_driver, workspace_scope
from pheasant.persistence.derived_indexes import BACKGROUND_INDEXES
from pheasant.sync.locks import SourceLease

logger = logging.getLogger(__name__)

LEASE = "__derived_indexes__"
START_DELAY_SECONDS = 30.0
RETRY_SECONDS = 300.0
WATCH_SECONDS = 0.5
BUILD_TIMEOUT = "600s"
DONE, LATER, FAILED = "done", "later", "failed"


def index_state(state: Any, name: str) -> bool | None:
    with workspace_scope.pool(), workspace_scope.system():
        rows = state.rows(
            "SELECT indisvalid AS ok FROM pg_index WHERE indexrelid = to_regclass(?)", (name,)
        )
    return bool(rows[0]["ok"]) if rows else None


def pending(state: Any) -> list[str]:
    return [name for name in BACKGROUND_INDEXES if index_state(state, name) is not True]


def _someone_is_starting(state: Any) -> bool:
    from pheasant.persistence.backends import SCHEMA_LOCK_KEY

    with workspace_scope.pool(), workspace_scope.system():
        return bool(
            state.rows(
                "SELECT 1 AS x FROM pg_locks l WHERE l.locktype = 'advisory' "
                "AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
                "AND l.classid::bigint = ? AND l.objid::bigint = ? LIMIT 1",
                (SCHEMA_LOCK_KEY >> 32, SCHEMA_LOCK_KEY & 0xFFFFFFFF),
            )
        )


def _holds_anyone_up(state: Any, pid: int) -> bool:
    with workspace_scope.pool(), workspace_scope.system():
        return bool(
            state.rows(
                "SELECT 1 AS x FROM pg_stat_activity a WHERE a.datname = current_database() "
                "AND a.wait_event_type = 'Lock' AND ? = ANY(pg_blocking_pids(a.pid)) LIMIT 1",
                (pid,),
            )
        )


def _run_politely(state: Any, statement: str, stop: threading.Event) -> str:
    conn = pg_driver.connect(
        state.backend.dsn,
        autocommit=True,
        scoped=False,
        application_name="pheasant-index-builder",
        settings={"statement_timeout": BUILD_TIMEOUT},
    )
    failure: list[BaseException] = []
    finished = threading.Event()

    def run() -> None:
        try:
            conn.execute(statement)
        except BaseException as exc:  # noqa: BLE001 - reported by the caller
            failure.append(exc)
        finally:
            finished.set()

    yielded = False
    try:
        pid = conn.backend_pid
        threading.Thread(target=run, name="pheasant-index-build", daemon=True).start()
        while not finished.wait(WATCH_SECONDS):
            if yielded:
                continue
            if stop.is_set() or _someone_is_starting(state) or _holds_anyone_up(state, pid):
                yielded = True
                with workspace_scope.pool(), workspace_scope.system():
                    state.rows("SELECT pg_cancel_backend(?) AS sent", (pid,))
    finally:
        finished.wait(10.0)
        conn.close()
    if not failure:
        return DONE
    if yielded:
        return LATER
    raise failure[0]


def build(state: Any, name: str, stop: threading.Event | None = None) -> str:
    stop = stop or threading.Event()
    if _someone_is_starting(state):
        return LATER
    held = index_state(state, name)
    if held is True:
        return DONE
    if held is False:
        dropped = _run_politely(state, f"DROP INDEX CONCURRENTLY IF EXISTS {name}", stop)
        if dropped != DONE:
            return dropped
    outcome = _run_politely(
        state, f"CREATE INDEX CONCURRENTLY {name} ON {BACKGROUND_INDEXES[name]}", stop
    )
    if outcome == DONE:
        logger.info("Built %s beside the region's writers", name)
    return outcome


class IndexBuilder:
    def __init__(
        self,
        state: Any,
        *,
        delay_seconds: float = START_DELAY_SECONDS,
        retry_seconds: float = RETRY_SECONDS,
    ) -> None:
        self.state = state
        self.delay_seconds = delay_seconds
        self.retry_seconds = retry_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="pheasant-indexes", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=15.0)

    def _run(self) -> None:
        wait = self.delay_seconds
        while not self._stop.wait(wait):
            if self.pass_once() == DONE:
                return
            wait = self.retry_seconds

    def pass_once(self) -> str:
        try:
            missing = pending(self.state)
            if not missing:
                return DONE
            lease = SourceLease(self.state, LEASE)
            if not lease.try_acquire():
                return LATER
            try:
                outcomes = {build(self.state, name, self._stop) for name in missing}
            finally:
                lease.release()
            return DONE if outcomes == {DONE} else LATER
        except Exception:  # noqa: BLE001 - searches answer without the index until it exists
            logger.warning(
                "A search index was not built; trying again in %d s",
                int(self.retry_seconds),
                exc_info=True,
            )
            return FAILED
