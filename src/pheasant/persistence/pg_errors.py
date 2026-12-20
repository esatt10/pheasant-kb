from __future__ import annotations

import socket


class Error(Exception):
    def __init__(self, message: str, *, sqlstate: str | None = None, fields: dict | None = None):
        super().__init__(message)
        self.sqlstate = sqlstate
        self.fields = dict(fields or {})


class InterfaceError(Error): ...


class DatabaseError(Error): ...


class OperationalError(DatabaseError): ...


class ConnectionLost(OperationalError): ...


class QueryCanceled(OperationalError): ...


class PoolTimeout(OperationalError): ...


class IntegrityError(DatabaseError): ...


class DataError(DatabaseError): ...


class ProgrammingError(DatabaseError): ...


class InternalError(DatabaseError): ...


def _error_class(sqlstate: str) -> type[Error]:
    if sqlstate == "57014":
        return QueryCanceled
    head = sqlstate[:2]
    if head in {"08", "53", "57", "58"}:
        return OperationalError
    if head == "23":
        return IntegrityError
    if head == "22":
        return DataError
    if head in {"42", "26", "34", "3F", "3D", "0A"}:
        return ProgrammingError
    if head in {"XX", "25", "40", "55", "P0"}:
        return InternalError
    return DatabaseError


def translate_error(exc: BaseException) -> BaseException:
    if isinstance(exc, Error):
        return exc
    try:
        import pg8000.exceptions as pg_exceptions
    except ModuleNotFoundError:
        return exc

    if isinstance(exc, pg_exceptions.DatabaseError) and exc.args and isinstance(exc.args[0], dict):
        fields = {str(key): str(value) for key, value in exc.args[0].items()}
        sqlstate = fields.get("C") or None
        message = fields.get("M") or str(exc)
        return _error_class(sqlstate or "")(message, sqlstate=sqlstate, fields=fields)
    if isinstance(exc, pg_exceptions.InterfaceError):
        text = str(exc.args[0]) if exc.args else str(exc)
        cause = exc.__cause__
        if text in {"network error", "connection is closed"} or isinstance(cause, OSError):
            detail = f": {cause}" if cause is not None else ""
            return ConnectionLost(f"server closed the connection unexpectedly ({text}{detail})")
        return InterfaceError(text)
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return ConnectionLost(f"the connection timed out: {exc}")
    if isinstance(exc, OSError):
        return ConnectionLost(f"the connection failed: {exc}")
    return exc
