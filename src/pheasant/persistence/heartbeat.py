from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

BEAT_TIMEOUT_MS = 10_000

WARN_EVERY = 6


class HeartbeatWriter:
    def __init__(self, state: Any) -> None:
        self.state = state
        self._conn: Any = None

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        backend = self.state.backend
        if getattr(backend, "dsn", None) is None:
            if "RETURNING" in sql.upper():
                return [dict(row) for row in self.state.execute_returning(sql, params)]
            self.state.execute(sql, params)
            return []
        conn = self._connect(backend)
        try:
            compiled = backend.dialect.compile(sql)
            result = conn.execute(compiled.text, compiled.bind(params))
            if result.columns is None:
                return []
            return [dict(zip(result.columns, row, strict=True)) for row in result.rows]
        except Exception:
            self.reset()
            raise

    def _connect(self, backend: Any) -> Any:
        if self._conn is None or self._conn.closed:
            from pheasant.persistence import pg_driver

            self._conn = pg_driver.connect(
                backend.dsn,
                autocommit=True,
                connect_timeout=10,
                application_name="pheasant-heartbeat",
                settings={"statement_timeout": str(BEAT_TIMEOUT_MS)},
            )
        return self._conn

    def reset(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - already broken is fine
                pass

    close = reset


class Heartbeat:
    def __init__(
        self,
        state: Any,
        name: str,
        beat: Callable[[HeartbeatWriter], bool | None],
        interval_s: float,
        *,
        on_failure: Callable[[int], bool | None] | None = None,
    ) -> None:
        self.name = name
        self.beat = beat
        self.interval_s = interval_s
        self.on_failure = on_failure
        self.writer = HeartbeatWriter(state)
        self.failures = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> Heartbeat:
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name=f"pheasant-{self.name}", daemon=True
        )
        self._thread.start()
        return self

    def stop(self, timeout_s: float | None = None) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(1.0, self.interval_s * 2) if timeout_s is None else timeout_s)
        self.writer.close()

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            try:
                keep = self.beat(self.writer)
            except Exception as exc:  # noqa: BLE001 - a failed beat is retried, not fatal
                self.failures += 1
                if self.failures == 1 or self.failures % WARN_EVERY == 0:
                    logger.warning(
                        "%s heartbeat failed (%d in a row): %s", self.name, self.failures, exc
                    )
                if self.on_failure is not None and self.on_failure(self.failures) is False:
                    return
                continue
            if self.failures:
                logger.warning(
                    "%s heartbeat recovered after %d failed beats", self.name, self.failures
                )
                self.failures = 0
            if keep is False:
                return
