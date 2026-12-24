from __future__ import annotations

import datetime as _dt
import decimal
import itertools
import logging
import re
import socket
import ssl
import uuid
from collections import OrderedDict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from pheasant.persistence import time_travel
from pheasant.persistence.pg_dsn import (
    DEFAULT_CONNECT_TIMEOUT,
    KEEPALIVE_COUNT,
    KEEPALIVE_IDLE_SECONDS,
    KEEPALIVE_INTERVAL_SECONDS,
    ConnectParams,
    _ssl_context,
    _startup_options,
    apply_keepalives,
    parse_dsn,
)
from pheasant.persistence.pg_errors import (
    ConnectionLost,
    DatabaseError,
    DataError,
    Error,
    IntegrityError,
    InterfaceError,
    InternalError,
    OperationalError,
    PoolTimeout,
    ProgrammingError,
    QueryCanceled,
    _error_class,
    translate_error,
)

__all__ = [
    "DEFAULT_CONNECT_TIMEOUT",
    "DEFAULT_POOL_TIMEOUT",
    "EXECUTEMANY_BLOCK_BYTES",
    "EXECUTEMANY_BLOCK_ROWS",
    "IDLE_CHECK_SECONDS",
    "KEEPALIVE_COUNT",
    "KEEPALIVE_IDLE_SECONDS",
    "KEEPALIVE_INTERVAL_SECONDS",
    "PREPARED_MAX",
    "PREPARE_THRESHOLD",
    "ConnectParams",
    "Connection",
    "ConnectionLost",
    "ConnectionPool",
    "Cursor",
    "DataError",
    "DatabaseError",
    "Error",
    "IntegrityError",
    "InterfaceError",
    "InternalError",
    "OperationalError",
    "PoolTimeout",
    "ProgrammingError",
    "QueryCanceled",
    "Result",
    "_error_class",
    "_ssl_context",
    "apply_keepalives",
    "connect",
    "param_oid",
    "parse_dsn",
    "translate_error",
]

logger = logging.getLogger(__name__)

PREPARE_THRESHOLD = 5

PREPARED_MAX = 100

EXECUTEMANY_BLOCK_ROWS = 1000

EXECUTEMANY_BLOCK_BYTES = 4 * 1024 * 1024

_READ_BUFFER_BYTES = 256 * 1024


_SETTINGS = {"jit": "off"}


def connect(
    dsn: str | ConnectParams,
    *,
    autocommit: bool = False,
    application_name: str | None = None,
    connect_timeout: float | None = None,
    settings: Mapping[str, str] | None = None,
    scoped: bool = True,
) -> Connection:
    import pg8000.native

    params = dsn if isinstance(dsn, ConnectParams) else parse_dsn(dsn)
    timeout = connect_timeout or params.connect_timeout or DEFAULT_CONNECT_TIMEOUT
    name = application_name or params.application_name
    sock: socket.socket | None = None
    try:
        unix = params.unix_socket
        if unix is not None:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)  # type: ignore[attr-defined]
            sock.settimeout(timeout)
            sock.connect(unix)
        else:
            sock = socket.create_connection((params.hostaddr or params.host, params.port), timeout)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            apply_keepalives(sock)
        ssl_context = _ssl_context(params)
        if isinstance(ssl_context, ssl.SSLContext) and params.hostaddr:
            pass
        raw = pg8000.native.Connection(
            params.user,
            host=params.host,
            database=params.database,
            port=params.port,
            password=params.password,
            ssl_context=ssl_context,
            application_name=name,
            startup_params=_startup_options(params.options, {**_SETTINGS, **(settings or {})}),
            sock=sock,
        )
    except Exception as exc:  # noqa: BLE001 - normalized below
        if sock is not None:
            try:
                sock.close()
            except OSError:  # pragma: no cover
                pass
        error = translate_error(exc)
        if isinstance(error, ConnectionLost):
            raise ConnectionLost(
                f"could not connect to {params.redacted()}: {error}", sqlstate=None
            ) from exc
        if error is exc:
            raise
        raise error from exc
    raw._usock.settimeout(None)
    raw._sock = raw._usock.makefile(mode="rwb", buffering=_READ_BUFFER_BYTES)
    return Connection(raw, autocommit=autocommit, scoped=scoped)


_INT2, _INT4, _INT8, _NUMERIC = 21, 23, 20, 1700
_INT2_ARRAY, _INT4_ARRAY, _INT8_ARRAY = 1005, 1007, 1016
_FLOAT8, _BOOL, _BYTEA, _UUID = 701, 16, 17, 2950
_TIMESTAMP, _TIMESTAMPTZ, _DATE, _TIME, _INTERVAL = 1114, 1184, 1082, 1083, 1186
_UNKNOWN = 0


def _int_oid(value: int) -> int:
    if -32768 <= value <= 32767:
        return _INT2
    if -2147483648 <= value <= 2147483647:
        return _INT4
    if -9223372036854775808 <= value <= 9223372036854775807:
        return _INT8
    return _NUMERIC


def param_oid(value: Any) -> int:
    kind = type(value)
    if kind is str or value is None:
        return _UNKNOWN
    if kind is bool:
        return _BOOL
    if kind is int:
        return _int_oid(value)
    if kind is float:
        return _FLOAT8
    if kind in (bytes, bytearray, memoryview):
        return _BYTEA
    if kind is list or kind is tuple:
        items = [item for item in value if item is not None]
        if items and all(type(item) is int for item in items):
            widest = max(_int_oid(item) for item in items)
            return {_INT2: _INT2_ARRAY, _INT4: _INT4_ARRAY, _INT8: _INT8_ARRAY}.get(
                widest, _UNKNOWN
            )
        return _UNKNOWN
    if isinstance(value, _dt.datetime):
        return _TIMESTAMPTZ if value.tzinfo is not None else _TIMESTAMP
    if isinstance(value, _dt.date):
        return _DATE
    if isinstance(value, _dt.time):
        return _TIME
    if isinstance(value, _dt.timedelta):
        return _INTERVAL
    if isinstance(value, decimal.Decimal):
        return _NUMERIC
    if isinstance(value, uuid.UUID):
        return _UUID
    return _UNKNOWN


_LENGTH = __import__("struct").Struct("!i").unpack_from
_HEADER = __import__("struct").Struct("!ci").unpack_from


def _install_row_decoder(raw: Any) -> None:
    from pg8000.converters import string_in

    raw._pheasant_identity = string_in
    raw._pheasant_plans = {}


def _read_messages(raw: Any, context: Any) -> None:
    from pg8000.core import DATA_ROW, READY_FOR_QUERY

    read = raw._sock.read
    handlers = raw.message_types
    encoding = raw._client_encoding
    identity = raw._pheasant_identity
    plans = raw._pheasant_plans
    length = _LENGTH
    header = _HEADER
    plan_funcs: Any = None
    plan: tuple[Any, ...] = ()
    rows: list[Any] | None = None
    try:
        while True:
            head = read(5)
            if len(head) < 5:
                head = _read_rest(read, head, 5)
            code, size = header(head)
            size -= 4
            data = read(size) if size else b""
            if len(data) < size:
                data = _read_rest(read, data, size)
            if code == DATA_ROW:
                funcs = context.input_funcs
                if funcs is not plan_funcs:
                    cached = plans.get(id(funcs))
                    if cached is None or cached[0] is not funcs:
                        cached = (funcs, tuple(None if f is identity else f for f in funcs))
                        if len(plans) > 64:
                            plans.clear()
                        plans[id(funcs)] = cached
                    plan_funcs, plan = funcs, cached[1]
                    rows = context.rows
                row: list[Any] = []
                append = row.append
                position = 2
                for func in plan:
                    value_size = length(data, position)[0]
                    position += 4
                    if value_size < 0:
                        append(None)
                        continue
                    end = position + value_size
                    text = data[position:end].decode(encoding)
                    position = end
                    append(text if func is None else func(text))
                rows.append(row)  # type: ignore[union-attr]
                continue
            handlers[code](data, context)
            if code == READY_FOR_QUERY:
                break
            plan_funcs = None
    except OSError as exc:
        import pg8000.exceptions

        raise pg8000.exceptions.InterfaceError("network error") from exc
    if context.error is not None:
        raise context.error


def _read_rest(read: Any, first: bytes, size: int) -> bytes:
    buffer = bytearray(first)
    while len(buffer) < size:
        block = read(size - len(buffer))
        if not block:
            import pg8000.exceptions

            raise pg8000.exceptions.InterfaceError("network error")
        buffer.extend(block)
    return bytes(buffer)


_PACK_I32 = __import__("struct").Struct("!i").pack
_PACK_U16 = __import__("struct").Struct("!H").pack
_MAX_QUERY_PARAMETERS = 65_535
_NULL_VALUE = _PACK_I32(-1)


def _validate_parameter_count(count: int) -> None:
    if count > _MAX_QUERY_PARAMETERS:
        raise ProgrammingError(
            f"{count:,} query parameters exceed the PostgreSQL limit of {_MAX_QUERY_PARAMETERS:,}."
        )


def _message(code: bytes, body: bytes | bytearray) -> bytes:
    return code + _PACK_I32(len(body) + 4) + bytes(body)


_SYNC = _message(b"S", b"")
_EXECUTE = _message(b"E", b"\x00" + _PACK_I32(0))


def _parse_message(name: bytes, sql: str, oids: Sequence[int], encoding: str) -> bytes:
    body = bytearray(name)
    body += sql.encode(encoding) + b"\x00"
    body += _PACK_U16(len(oids))
    for oid in oids:
        body += _PACK_I32(oid)
    return _message(b"P", body)


def _bind_message(name: bytes, encoded: Sequence[bytes | None]) -> bytes:
    body = bytearray(b"\x00")
    body += name
    body += b"\x00\x00"
    body += _PACK_U16(len(encoded))
    for value in encoded:
        if value is None:
            body += _NULL_VALUE
        else:
            body += _PACK_I32(len(value))
            body += value
    body += b"\x00\x00"
    return _message(b"B", body)


_BEGIN_MESSAGES = _message(b"P", b"\x00BEGIN\x00\x00\x00") + _bind_message(b"\x00", ()) + _EXECUTE
_BEGIN_SNAPSHOT_MESSAGES = (
    _message(b"P", b"\x00BEGIN ISOLATION LEVEL REPEATABLE READ, READ ONLY\x00\x00\x00")
    + _bind_message(b"\x00", ())
    + _EXECUTE
)


_UNPIPELINED = re.compile(
    r"\s*(?:VACUUM|CHECKPOINT|REINDEX|CLUSTER|ALTER\s+SYSTEM|(?:CREATE|DROP|ALTER)\s+DATABASE"
    r"|(?:CREATE|DROP)\s+TABLESPACE|(?:CREATE|DROP)\s+INDEX\s+CONCURRENTLY)\b",
    re.IGNORECASE,
)


_PLANNER: ContextVar[str | None] = ContextVar("pheasant_planner_settings", default=None)


@contextmanager
def planner_settings(**settings: str) -> Iterator[None]:
    if not all(re.fullmatch(r"[a-z_]+=[a-z0-9_.]+", f"{k}={v}") for k, v in settings.items()):
        raise ValueError(f"not a planner setting: {settings}")
    calls = " || ".join(f"set_config('{k}', '{v}', true)" for k, v in settings.items())
    token = _PLANNER.set(f"SELECT 1 WHERE ({calls}) IS NULL" if calls else None)
    try:
        yield
    finally:
        _PLANNER.reset(token)


def _scope_messages(raw: Any) -> bytes:
    from pheasant.persistence.workspace_scope import prelude_sql

    return _setting_messages(raw, prelude_sql())


def _setting_messages(raw: Any, sql: str | None) -> bytes:
    if sql is None:
        return b""
    return (
        _parse_message(b"\x00", sql, (), raw._client_encoding)
        + _bind_message(b"\x00", ())
        + _EXECUTE
    )


_ARRAY_ITEMS = frozenset({str, int, float, type(None)})


def _array_item(item: Any) -> str:
    if type(item) is str:
        return '"' + item.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return "NULL" if item is None else str(item)


def _encode_values(raw: Any, values: Sequence[Any]) -> list[bytes | None]:
    encoding = raw._client_encoding
    out: list[bytes | None] = []
    append = out.append
    for value in values:
        kind = type(value)
        if value is None:
            append(None)
        elif kind is str:
            append(value.encode(encoding))
        elif kind is int or kind is float:
            append(str(value).encode("ascii"))
        elif kind is bool:
            append(b"true" if value else b"false")
        elif kind is bytes or kind is bytearray or kind is memoryview:
            append(b"\\x" + bytes(value).hex().encode("ascii"))
        elif kind is list and value and _ARRAY_ITEMS.issuperset(map(type, value)):
            append(("{" + ",".join(map(_array_item, value)) + "}").encode(encoding))
        else:
            from pg8000.converters import make_param

            text = make_param(raw.py_types, list(value) if kind is tuple else value)
            append(None if text is None else str(text).encode(encoding))
    return out


@dataclass
class Result:
    columns: list[str] | None
    rows: list[list[Any]]
    rowcount: int


@dataclass
class _Prepared:
    name: bytes
    columns: Any
    input_funcs: Any


class Connection:
    def __init__(self, raw: Any, *, autocommit: bool = False, scoped: bool = True):
        self._raw = raw
        self._scoped = scoped
        self._begin = _BEGIN_MESSAGES
        _install_row_decoder(raw)
        self._autocommit = autocommit
        self._broken = False
        self._uses: dict[tuple[str, tuple[int, ...]], int] = {}
        self._prepared: OrderedDict[tuple[str, tuple[int, ...]], _Prepared] = OrderedDict()
        self._names = itertools.count(1)
        self._pending_close: list[bytes] = []
        self.returned_at: float | None = None

    @property
    def closed(self) -> bool:
        return self._broken or getattr(self._raw, "_sock", None) is None

    @property
    def autocommit(self) -> bool:
        return self._autocommit

    @autocommit.setter
    def autocommit(self, value: bool) -> None:
        if bool(value) != self._autocommit and self.in_transaction:
            raise InterfaceError("cannot change autocommit inside a transaction")
        self._autocommit = bool(value)

    @property
    def transaction_status(self) -> str:
        status = getattr(self._raw, "_transaction_status", None)
        return status.decode("ascii") if isinstance(status, bytes) else "I"

    @property
    def in_transaction(self) -> bool:
        return self.transaction_status != "I"

    @property
    def backend_pid(self) -> int | None:
        data = getattr(self._raw, "_backend_key_data", None)
        return int.from_bytes(data[:4], "big") if data else None

    def _guard(self) -> Any:
        if self.closed:
            raise ConnectionLost("the connection is closed")
        return self._raw

    def _fail(self, exc: BaseException) -> BaseException:
        error = translate_error(exc)
        if isinstance(error, ConnectionLost):
            self._broken = True
        if isinstance(error, DatabaseError) and error.sqlstate in {"26000", "0A000"}:
            self._prepared.clear()
            self._uses.clear()
        return error

    def _begin_bytes(self, sql: str = "") -> bytes:
        if self.in_transaction:
            return b""
        if self._autocommit:
            return b"" if _UNPIPELINED.match(sql) else self._scope_bytes()
        begin, self._begin = self._begin, _BEGIN_MESSAGES
        return begin + self._scope_bytes()

    def _scope_bytes(self) -> bytes:
        if not self._scoped:
            return _setting_messages(self._raw, _PLANNER.get())
        return (
            _scope_messages(self._raw)
            + _setting_messages(self._raw, time_travel.prelude_sql())
            + _setting_messages(self._raw, _PLANNER.get())
        )

    def begin_repeatable_read(self) -> None:
        if self.in_transaction or self._autocommit:
            raise InterfaceError("a snapshot must open its own transaction")
        self._begin = _BEGIN_SNAPSHOT_MESSAGES
        try:
            self.execute("SELECT 1")
        finally:
            self._begin = _BEGIN_MESSAGES

    def _close_bytes(self, raw: Any) -> bytes:
        if not self._pending_close:
            return b""
        out = bytearray()
        while self._pending_close:
            name = self._pending_close.pop()
            out += _message(b"C", b"S" + name)
            raw._statement_nums.discard(name)
        return bytes(out)

    def _send_and_read(self, raw: Any, payload: bytearray | bytes, context: Any) -> None:
        sock = raw._sock
        try:
            sock.write(payload)
            sock.write(_SYNC)
            sock.flush()
        except (OSError, ValueError, AttributeError) as exc:
            import pg8000.exceptions

            raise pg8000.exceptions.InterfaceError("network error") from exc
        _read_messages(raw, context)

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Result:
        raw = self._guard()
        from pg8000.core import NULL_BYTE, Context

        values = tuple(params)
        _validate_parameter_count(len(values))
        oids = tuple(param_oid(value) for value in values)
        key = (sql, oids)
        prepared = self._prepared.get(key)
        context = Context(sql)
        name = NULL_BYTE
        try:
            encoded = _encode_values(raw, values)
            payload = bytearray(self._close_bytes(raw))
            payload += self._begin_bytes(sql)
            if prepared is not None:
                self._prepared.move_to_end(key)
                context.columns = prepared.columns
                context.input_funcs = prepared.input_funcs
                if prepared.columns is not None:
                    context.rows = []
                payload += _bind_message(prepared.name, encoded)
            else:
                uses = self._uses.get(key, 0) + 1
                self._uses[key] = uses
                if uses >= PREPARE_THRESHOLD:
                    name = f"pheasant_{next(self._names)}".encode("ascii") + NULL_BYTE
                payload += _parse_message(name, sql, oids, raw._client_encoding)
                payload += _message(b"D", b"S" + name)
                payload += _bind_message(name, encoded)
            payload += _EXECUTE
            self._send_and_read(raw, payload, context)
        except Exception as exc:  # noqa: BLE001 - normalized
            raise self._fail(exc) from exc
        if prepared is None and name != NULL_BYTE:
            self._uses.pop(key, None)
            raw._statement_nums.add(name)
            self._prepared[key] = _Prepared(name, context.columns, context.input_funcs)
            if len(self._prepared) > PREPARED_MAX:
                _, evicted = self._prepared.popitem(last=False)
                self._pending_close.append(evicted.name)
        if len(self._uses) > 4 * PREPARED_MAX:
            self._uses.clear()
        return self._result(context)

    @staticmethod
    def _result(context: Any) -> Result:
        columns = None
        if context.columns:
            columns = [str(column["name"]) for column in context.columns]
        rows = context.rows if context.rows is not None else []
        rowcount = context.row_count
        return Result(columns, rows, -1 if rowcount is None else int(rowcount))

    def executemany(self, sql: str, seq: Iterable[Sequence[Any]]) -> int:
        rows = [tuple(row) for row in seq]
        if not rows:
            return 0
        raw = self._guard()
        from pg8000.core import NULL_BYTE, Context

        width = len(rows[0])
        _validate_parameter_count(width)
        if any(len(row) != width for row in rows):
            raise ProgrammingError("All executemany rows must have the same number of parameters.")
        oids: list[int] = []
        for column in range(width):
            kinds = {param_oid(row[column]) for row in rows if row[column] is not None}
            oids.append(kinds.pop() if len(kinds) == 1 else _UNKNOWN)
        total = 0
        try:
            payload = bytearray(self._close_bytes(raw))
            payload += self._begin_bytes(sql)
            payload += _parse_message(NULL_BYTE, sql, tuple(oids), raw._client_encoding)
            payload += _message(b"D", b"S" + NULL_BYTE)
            pending = 0
            context = Context(sql)
            for row in rows:
                payload += _bind_message(NULL_BYTE, _encode_values(raw, row))
                payload += _EXECUTE
                pending += 1
                if pending >= EXECUTEMANY_BLOCK_ROWS or len(payload) >= EXECUTEMANY_BLOCK_BYTES:
                    self._send_and_read(raw, payload, context)
                    total += max(0, context.row_count or 0)
                    context = Context(sql, columns=context.columns, input_funcs=context.input_funcs)
                    payload = bytearray()
                    pending = 0
            if pending:
                self._send_and_read(raw, payload, context)
                total += max(0, context.row_count or 0)
        except Exception as exc:  # noqa: BLE001 - normalized
            raise self._fail(exc) from exc
        return total

    def execute_script(self, script: str) -> Result:
        raw = self._guard()
        try:
            if not self._autocommit and not self.in_transaction:
                raw.execute_simple("BEGIN")
            context = raw.execute_simple(script)
        except Exception as exc:  # noqa: BLE001 - normalized
            raise self._fail(exc) from exc
        return self._result(context)

    def commit(self) -> None:
        if self.closed or not self.in_transaction:
            return
        try:
            context = self._raw.execute_simple("COMMIT")
        except Exception as exc:  # noqa: BLE001 - normalized
            raise self._fail(exc) from exc
        del context

    def rollback(self) -> None:
        if self.closed or not self.in_transaction:
            return
        try:
            self._raw.execute_simple("ROLLBACK")
        except Exception as exc:  # noqa: BLE001 - normalized
            raise self._fail(exc) from exc

    def ping(self) -> None:
        try:
            self._guard().execute_simple("")
        except Exception as exc:  # noqa: BLE001 - normalized
            raise self._fail(exc) from exc

    def close(self) -> None:
        raw, self._broken = self._raw, True
        try:
            raw.close()
        except Exception:  # noqa: BLE001 - closing a broken connection is fine
            pass

    def query(self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()) -> Cursor:
        from pheasant.persistence.sql import POSTGRES

        compiled = POSTGRES.compile(sql)
        values = compiled.bind(params)
        if values:
            return Cursor(self.execute(compiled.text, values))
        return Cursor(self.execute_script(compiled.text))

    def __enter__(self) -> Connection:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                self.commit()
            else:
                self.rollback()
        finally:
            self.close()


class Cursor:
    def __init__(self, result: Result):
        self._result = result
        self._position = 0

    @property
    def description(self) -> list[tuple[str]] | None:
        if self._result.columns is None:
            return None
        return [(name,) for name in self._result.columns]

    @property
    def rowcount(self) -> int:
        return self._result.rowcount

    def fetchone(self) -> tuple[Any, ...] | None:
        if self._position >= len(self._result.rows):
            return None
        row = self._result.rows[self._position]
        self._position += 1
        return tuple(row)

    def fetchall(self) -> list[tuple[Any, ...]]:
        rows = self._result.rows[self._position :]
        self._position = len(self._result.rows)
        return [tuple(row) for row in rows]

    def __iter__(self):
        return iter(self.fetchall())


from pheasant.persistence.pg_pool import (  # noqa: E402
    DEFAULT_POOL_TIMEOUT,
    IDLE_CHECK_SECONDS,
    ConnectionPool,
)
