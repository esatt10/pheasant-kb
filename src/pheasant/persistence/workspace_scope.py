from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

ALL = "*"
NONE = ""
APP_ROLE = "pheasant_app"
READ_SETTING = "pheasant.workspace_id"
WRITE_SETTING = "pheasant.write_workspace"
KB_SETTING = "pheasant.write_kb"
PRINCIPAL_SETTING = "pheasant.principal"
SYSTEM_SETTING = "pheasant.system"

_SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:~@-]{0,127}$")

_SCOPE: ContextVar[str | None] = ContextVar("pheasant_workspace_scope", default=None)
_KB: ContextVar[str | None] = ContextVar("pheasant_workspace_kb", default=None)
_TENANT: ContextVar[str | None] = ContextVar("pheasant_workspace_tenant", default=None)
_REQUEST: ContextVar[str | None] = ContextVar("pheasant_request_workspace", default=None)
_COMPANY_CALLER: ContextVar[bool] = ContextVar("pheasant_company_caller", default=False)
OPERATOR = "@operator"
_PRINCIPAL: ContextVar[str | None] = ContextVar("pheasant_request_principal", default=None)
SYSTEM = "\x00system"


@dataclass
class _Region:
    default_workspace: str = ""
    default_kb: str = ""
    enforced: bool = False
    role: str = APP_ROLE
    serving: bool = False


REGION = _Region()


def configure(default_workspace: str, *, default_kb: str = "", enforced: bool = False) -> None:
    REGION.default_workspace = str(default_workspace or "")
    REGION.default_kb = str(default_kb or default_workspace or "")
    REGION.enforced = bool(enforced)
    if not REGION.enforced:
        REGION.serving = False


def valid(workspace: str | None) -> bool:
    return bool(workspace) and bool(_SAFE.match(str(workspace)))


def current() -> str:
    bound = _SCOPE.get()
    return ALL if bound is None else bound


def bound() -> str | None:
    return _SCOPE.get()


def current_kb() -> str | None:
    return _KB.get()


def bind_request(workspace: str | None, *, company_caller: bool = False) -> tuple[object, object]:
    return _REQUEST.set(workspace), _COMPANY_CALLER.set(company_caller)


def reset_request(tokens: tuple[object, object]) -> None:
    request, caller = tokens
    _COMPANY_CALLER.reset(caller)  # type: ignore[arg-type]
    _REQUEST.reset(request)  # type: ignore[arg-type]


def accountable_principal() -> str | None:
    if not REGION.enforced:
        return None
    from pheasant.security.identity import current_identity

    identity = current_identity()
    return identity.principal if identity is not None else None


def is_company_caller() -> bool:
    return _COMPANY_CALLER.get()


def accountable_workspace() -> str | None:
    if not REGION.enforced:
        return None
    for scope in (_REQUEST.get(), _SCOPE.get()):
        if scope is not None and scope != ALL:
            return scope
    return OPERATOR


def bind_tenant(tenant: str | None) -> object:
    return _TENANT.set((tenant or "").strip().lower() or None)


def reset_tenant(token: object) -> None:
    _TENANT.reset(token)  # type: ignore[arg-type]


def home_tenant() -> str | None:
    return _TENANT.get()


def bind_principal(principal: str | None) -> object:
    return _PRINCIPAL.set(None if principal is None else str(principal).strip().lower())


def reset_principal(token: object) -> None:
    _PRINCIPAL.reset(token)  # type: ignore[arg-type]


def request_principal() -> str | None:
    value = _PRINCIPAL.get()
    return None if value == SYSTEM else value


def is_system() -> bool:
    value = _PRINCIPAL.get()
    return value == SYSTEM or (value is None and not (REGION.serving and REGION.enforced))


def is_request() -> bool:
    return not is_system()


def serve_requests() -> None:
    REGION.serving = True


@contextmanager
def as_principal(principal: str | None) -> Iterator[None]:
    token = bind_principal("" if principal is None else principal)
    try:
        yield
    finally:
        reset_principal(token)


@contextmanager
def system() -> Iterator[None]:
    token = _PRINCIPAL.set(SYSTEM)
    try:
        yield
    finally:
        _PRINCIPAL.reset(token)


def is_pool() -> bool:
    return current() == ALL


def workspace() -> str:
    scope = current()
    if scope in (ALL, NONE):
        return REGION.default_workspace
    return scope


def settings_key(configured: str) -> str:
    scope = _SCOPE.get()
    if scope is None or scope in (ALL, NONE):
        return configured
    return scope


def set_scope(workspace: str | None, kb: str | None = None) -> tuple[object, object]:
    value = None if workspace is None else _normalize(workspace)
    return _SCOPE.set(value), _KB.set(kb)


def reset_scope(tokens: tuple[object, object]) -> None:
    scope_token, kb_token = tokens
    _KB.reset(kb_token)  # type: ignore[arg-type]
    _SCOPE.reset(scope_token)  # type: ignore[arg-type]


@contextmanager
def bind(workspace: str | None, kb: str | None = None) -> Iterator[None]:
    tokens = set_scope(workspace, kb)
    try:
        yield
    finally:
        reset_scope(tokens)


@contextmanager
def bind_kb(kb: str | None) -> Iterator[None]:
    token = _KB.set(kb)
    try:
        yield
    finally:
        _KB.reset(token)


@contextmanager
def pool() -> Iterator[None]:
    with bind(ALL, _KB.get()):
        yield


def _normalize(value: str) -> str:
    text = str(value)
    if text in (ALL, NONE):
        return text
    return text if valid(text) else NONE


def _literal(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def prelude_sql() -> str | None:
    if not REGION.enforced:
        return None
    scope = current()
    write = workspace()
    kb = _KB.get() or ""
    parts = [
        f"set_config('{READ_SETTING}', {_literal(scope)}, true)",
        f"set_config('{WRITE_SETTING}', {_literal(write)}, true)",
        f"set_config('{KB_SETTING}', {_literal(kb)}, true)",
    ]
    system_on = is_system()
    principal = request_principal()
    parts.append(f"set_config('{PRINCIPAL_SETTING}', {_literal(principal or '')}, true)")
    parts.append(f"set_config('{SYSTEM_SETTING}', {_literal('on' if system_on else 'off')}, true)")
    if scope != ALL or not system_on:
        parts.append(f"set_config('role', {_literal(REGION.role)}, true)")
    return "SELECT 1 WHERE (" + " || ".join(parts) + ") IS NULL"


def token(workspace: str | None) -> str:
    value = str(workspace or "")
    if not value or value == REGION.default_workspace:
        return ""
    slug = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")[:24] or "w"
    return f"{slug}_{hashlib.sha256(value.encode()).hexdigest()[:8]}"


def partition_table(workspace: str) -> str:
    digest = hashlib.sha256(str(workspace).encode()).hexdigest()[:12]
    return f"chunks_fts_w_{digest}"
