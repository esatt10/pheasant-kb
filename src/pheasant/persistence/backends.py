from __future__ import annotations

import logging
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from pheasant.persistence import time_travel
from pheasant.persistence.pg_liveness import is_disconnect
from pheasant.persistence.sql import POSTGRES, Dialect, Row
from pheasant.telemetry.spans import instrument

logger = logging.getLogger(__name__)

BUSY_TIMEOUT_MS = 60_000

STATEMENT_TIMEOUT_MS = 0

SCHEMA_LOCK_KEY = 0x5048454153414E54


def _result_rows(columns: list[str], rows: list[list[Any]]) -> list[Row]:
    order = list(dict.fromkeys(columns))
    return [Row(zip(columns, values, strict=True), order) for values in rows]


class StateBackend(ABC):
    dialect: Dialect

    @abstractmethod
    def rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[Row]: ...
    @abstractmethod
    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None: ...
    def statement(self, sql: str, params: tuple[Any, ...] = ()) -> tuple[list[Row], int]:
        return self.rows(sql, params), 0

    @abstractmethod
    def executemany(self, sql: str, seq: list[tuple[Any, ...]]) -> None: ...
    @abstractmethod
    def executescript(self, script: str) -> None: ...
    @abstractmethod
    def commit(self) -> None: ...

    def after_commit(self, callback: Callable[[], Any]) -> bool:
        return False

    @abstractmethod
    def close(self) -> None: ...

    @abstractmethod
    def table_columns(self, table: str) -> set[str]: ...
    def reads_from_any_thread(self) -> bool:
        return False

    @contextmanager
    def schema_lock(self):
        yield

    @property
    def description(self) -> str:
        return self.dialect.name


class _PgResult:
    __slots__ = ("_rows", "rowcount")

    def __init__(self, rows: list[Row], rowcount: int = 0):
        self._rows = rows
        self.rowcount = rowcount

    def __iter__(self):
        return iter(self._rows)

    def fetchall(self) -> list[Row]:
        return list(self._rows)

    def fetchone(self) -> Row | None:
        return self._rows[0] if self._rows else None


class _PgConnection:
    __slots__ = ("_backend",)

    def __init__(self, backend: PostgresBackend):
        self._backend = backend

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _PgResult:
        rows, rowcount = self._backend.statement(sql, params)
        return _PgResult(rows, rowcount)

    def executemany(self, sql: str, seq: list[tuple[Any, ...]]) -> None:
        self._backend.executemany(sql, seq)

    def executescript(self, script: str) -> None:
        self._backend.executescript(script)

    def commit(self) -> None:
        self._backend.commit()

    def rollback(self) -> None:
        self._backend._abort()

    def __enter__(self) -> _PgConnection:
        self._backend.enter_transaction()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self._backend.exit_transaction()
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False


class TransactionBroken(RuntimeError): ...


class _Atomic:
    def __init__(self) -> None:
        self.broken = False
        self.after: list[Callable[[], Any]] = []

    def require_whole(self) -> None:
        if self.broken:
            raise TransactionBroken("a statement failed, so none of this transaction is kept")


class PostgresBackend(StateBackend):
    dialect = POSTGRES

    def __init__(
        self,
        dsn: str,
        *,
        pool_size: int = 10,
        application_name: str = "pheasant",
        scoped: bool = True,
    ):
        try:
            import pg8000  # noqa: F401
            import sqlalchemy  # noqa: F401
        except ModuleNotFoundError as exc:  # pragma: no cover - dep-gated
            raise RuntimeError(
                "storage.backend is 'postgres' but the PostgreSQL driver is not installed. "
                "Install pheasant with the postgres extra: pip install 'pheasant-kb[postgres]'"
            ) from exc
        from pheasant.persistence.pg_driver import ConnectionPool

        self.dsn = dsn
        self._local = threading.local()
        self._pool = ConnectionPool(
            dsn,
            max_size=max(1, int(pool_size)),
            application_name=application_name,
            autocommit=False,
            scoped=scoped,
        )

    @property
    def conn(self) -> _PgConnection:
        adapter = getattr(self._local, "adapter", None)
        if adapter is None:
            adapter = _PgConnection(self)
            self._local.adapter = adapter
        return adapter

    def _conn(self):
        conn = getattr(self._local, "conn", None)
        if conn is None:
            from pheasant.request_budget import DeadlineExceeded, remaining_seconds

            remaining = remaining_seconds()
            if remaining is not None and remaining <= 0:
                raise DeadlineExceeded("assistant request deadline exceeded")
            pool_wait_started = time.perf_counter()
            try:
                conn = (
                    self._pool.getconn()
                    if remaining is None
                    else self._pool.getconn(timeout=remaining)
                )
            except Exception:
                if remaining_seconds() is not None and (remaining_seconds() or 0) <= 0:
                    raise DeadlineExceeded("assistant request deadline exceeded") from None
                raise
            finally:
                from pheasant.request_budget import record_active_timing

                record_active_timing("postgres_pool_wait", time.perf_counter() - pool_wait_started)
            self._local.conn = conn
        return conn

    @property
    def _pending(self) -> bool:
        return bool(getattr(self._local, "dirty", False)) or int(
            getattr(self._local, "depth", 0) or 0
        )

    def reads_from_any_thread(self) -> bool:
        return not self._pending

    def _finish(self) -> None:
        if not self._pending:
            self.release()

    @property
    def _atomic(self) -> _Atomic | None:
        return getattr(self._local, "atomic", None)

    @contextmanager
    def atomic(self) -> Iterator[_Atomic]:
        if self._pending:
            raise RuntimeError("a transaction is already open on this thread")
        held = _Atomic()
        self._local.atomic = held
        self.enter_transaction()
        try:
            yield held
            held.require_whole()
            self._conn().commit()
        except BaseException:
            self._local.atomic = None
            self._abort()
            raise
        self._local.atomic = None
        self.exit_transaction()
        self._local.dirty = False
        self._finish()
        for callback in held.after:
            callback()

    def after_commit(self, callback: Callable[[], Any]) -> bool:
        if self._atomic is None:
            return False
        self._atomic.after.append(callback)
        return True

    def _abort(self) -> None:
        if self._atomic is not None:
            self._atomic.broken = True
            return
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.rollback()
            except Exception:  # pragma: no cover - already-broken connection
                pass
        self._local.dirty = False
        self._local.depth = 0
        self.release()

    def rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[Row]:
        if self._pending:
            return self._rows_once(sql, params)
        try:
            return self._rows_once(sql, params)
        except Exception as exc:
            if not is_disconnect(exc):
                raise
            logger.warning("PostgreSQL connection dropped during a read; retrying once: %s", exc)
            try:
                self._pool.check()
            except Exception:  # pragma: no cover - the retry reports what is wrong
                logger.debug("pool check before the retry failed", exc_info=True)
            return self._rows_once(sql, params)

    @instrument("postgresql.rows_once", attributes={"db.system": "postgresql"}, require_parent=True)
    def _rows_once(self, sql: str, params: tuple[Any, ...] = ()) -> list[Row]:
        conn = self._conn()
        from pheasant.request_budget import DeadlineExceeded, remaining_seconds

        standalone = not self._pending
        if standalone:
            conn.autocommit = True
        remaining = remaining_seconds()
        timeout_installed = remaining is not None
        if timeout_installed and remaining <= 0:
            self.release()
            raise DeadlineExceeded("assistant request deadline exceeded")
        read_started = time.perf_counter()
        try:
            if timeout_installed:
                milliseconds = max(1, int(remaining * 1000))
                conn.execute(
                    "SELECT set_config('statement_timeout', $1, false)",
                    (f"{milliseconds}ms",),
                )
            result = self._run(conn, sql, params)
        except Exception as exc:
            if timeout_installed and standalone:
                try:
                    conn.execute("RESET statement_timeout")
                except Exception as reset_exc:
                    logger.warning(
                        "Could not restore PostgreSQL statement_timeout; discarding connection",
                        exc_info=True,
                    )
                    self._discard(conn)
                    from pheasant.request_budget import record_active_timing

                    record_active_timing("postgres_read", time.perf_counter() - read_started)
                    if (remaining_seconds() or 0) <= 0.05:
                        raise DeadlineExceeded(
                            "assistant request deadline exceeded during a PostgreSQL read"
                        ) from reset_exc
                    raise
            if standalone:
                self._restore_transactional(conn)
            self._abort()
            from pheasant.request_budget import record_active_timing

            record_active_timing("postgres_read", time.perf_counter() - read_started)
            if timeout_installed and (remaining_seconds() or 0) <= 0.05:
                raise DeadlineExceeded(
                    "assistant request deadline exceeded during a PostgreSQL read"
                ) from exc
            raise
        if timeout_installed:
            try:
                conn.execute("RESET statement_timeout")
            except Exception as exc:
                logger.warning(
                    "Could not restore PostgreSQL statement_timeout; discarding connection",
                    exc_info=True,
                )
                self._discard(conn)
                from pheasant.request_budget import record_active_timing

                record_active_timing("postgres_read", time.perf_counter() - read_started)
                if (remaining_seconds() or 0) <= 0.05:
                    raise DeadlineExceeded(
                        "assistant request deadline exceeded restoring PostgreSQL settings"
                    ) from exc
                raise
        if standalone:
            self._restore_transactional(conn)
        self._finish()
        from pheasant.request_budget import record_active_timing

        record_active_timing("postgres_read", time.perf_counter() - read_started)
        if timeout_installed and (remaining_seconds() or 0) <= 0:
            raise DeadlineExceeded("assistant request deadline exceeded during a PostgreSQL read")
        return result

    def _run(self, conn: Any, sql: str, params: Any) -> list[Row]:
        compiled = self.dialect.compile(sql)
        result = conn.execute(compiled.text, compiled.bind(params))
        self._local.rowcount = result.rowcount
        if result.columns is None:
            return []
        return _result_rows(result.columns, result.rows)

    def _discard(self, conn: Any) -> None:
        try:
            conn.close()
        except Exception:  # pragma: no cover - already broken
            pass
        try:
            self._pool.putconn(conn)
        finally:
            self._local.conn = None
            self._local.adapter = None

    @staticmethod
    def _restore_transactional(conn: Any) -> None:
        try:
            conn.autocommit = False
        except Exception:  # pragma: no cover - a broken connection
            logger.debug("Could not restore transactional mode", exc_info=True)

    @instrument("postgresql.statement", attributes={"db.system": "postgresql"}, require_parent=True)
    def statement(self, sql: str, params: tuple[Any, ...] = ()) -> tuple[list[Row], int]:
        conn = self._conn()
        try:
            result = self._run(conn, sql, params)
        except Exception:
            self._abort()
            raise
        self._local.dirty = True
        return result, int(self._local.rowcount)

    @instrument("postgresql.execute", attributes={"db.system": "postgresql"}, require_parent=True)
    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        conn = self._conn()
        try:
            self._run(conn, sql, params)
        except Exception:
            self._abort()
            raise
        self._local.dirty = True

    @instrument(
        "postgresql.executemany", attributes={"db.system": "postgresql"}, require_parent=True
    )
    def executemany(self, sql: str, seq: list[tuple[Any, ...]]) -> None:
        if not seq:
            return
        conn = self._conn()
        compiled = self.dialect.compile(sql)
        try:
            conn.executemany(compiled.text, [compiled.bind(row) for row in seq])
        except Exception:
            self._abort()
            raise
        self._local.dirty = True

    @instrument(
        "postgresql.executescript", attributes={"db.system": "postgresql"}, require_parent=True
    )
    def executescript(self, script: str) -> None:
        conn = self._conn()
        try:
            conn.execute_script(script)
            if self._atomic is None:
                conn.commit()
        except Exception:
            self._abort()
            raise
        if self._atomic is not None:
            return
        self._local.dirty = False
        self._finish()

    @instrument("postgresql.commit", attributes={"db.system": "postgresql"}, require_parent=True)
    def commit(self) -> None:
        if self._atomic is not None:
            return
        try:
            self._conn().commit()
        except Exception:
            self._abort()
            raise
        self._local.dirty = False
        self._finish()

    def begin_snapshot(self) -> None:
        self._conn().begin_repeatable_read()

    def enter_transaction(self) -> None:
        self._local.depth = int(getattr(self._local, "depth", 0) or 0) + 1

    def exit_transaction(self) -> None:
        self._local.depth = max(0, int(getattr(self._local, "depth", 0) or 0) - 1)

    def close(self) -> None:
        self.release()
        try:
            self._pool.close()
        except Exception:  # pragma: no cover
            pass

    def release(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            return
        try:
            conn.rollback()
        except Exception:  # pragma: no cover - already-broken connection
            pass
        try:
            self._pool.putconn(conn)
        except Exception:  # pragma: no cover
            pass
        self._local.conn = None
        self._local.adapter = None

    def table_columns(self, table: str) -> set[str]:
        with time_travel.latest():
            found = self.rows(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name=? AND table_schema=current_schema()",
                (table,),
            )
        return {str(row["column_name"]) for row in found}

    @contextmanager
    def schema_lock(self):
        self.enter_transaction()
        conn = self._conn()
        acquired = False
        try:
            conn.execute("SELECT pg_advisory_lock($1)", (SCHEMA_LOCK_KEY,))
            acquired = True
            yield
        except Exception:
            try:
                conn.rollback()
            except Exception:  # pragma: no cover - broken connection
                pass
            raise
        finally:
            if acquired:
                try:
                    conn.execute("SELECT pg_advisory_unlock($1)", (SCHEMA_LOCK_KEY,))
                    conn.commit()
                except Exception:  # pragma: no cover - connection loss releases it
                    logger.warning("Could not explicitly release the schema advisory lock")
            self._local.dirty = False
            self.exit_transaction()
            self._finish()

    @property
    def description(self) -> str:
        return "postgres"


def open_backend(dsn: str, *, pool_size: int = 10, scoped: bool = True) -> StateBackend:
    if not dsn:
        raise ValueError(
            "no DSN was resolved for the state database. Set storage.dsn_env to the "
            "name of an environment variable holding a PostgreSQL connection string."
        )
    return PostgresBackend(dsn, pool_size=pool_size, scoped=scoped)
