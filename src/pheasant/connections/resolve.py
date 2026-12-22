from __future__ import annotations

import os
import threading
import time
import weakref
from typing import Any

from pheasant.connections import oauth, providers, vault


class ConnectionUnavailable(RuntimeError): ...


_lock = threading.Lock()
_installed: dict[str, Any] = {}
_snapshot: dict[str, Any] = {"at": 0.0, "rows": None, "state": None}


def install(config: Any, state: Any) -> None:
    settings = getattr(getattr(config, "security", None), "connections", None)
    if settings is not None and not getattr(settings, "enabled", True):
        return
    state_path = getattr(getattr(config, "pheasant", None), "state_path", None)
    with _lock:
        _installed.update(
            state=weakref.ref(state),
            settings=settings,
            state_path=state_path,
            key=None,
        )
        _snapshot.update(at=0.0, rows=None, state=None)


def uninstall() -> None:
    with _lock:
        _installed.clear()
        _snapshot.update(at=0.0, rows=None, state=None)


def invalidate() -> None:
    with _lock:
        _snapshot.update(at=0.0, rows=None, state=None)


def installed_state() -> Any | None:
    ref = _installed.get("state")
    return ref() if ref is not None else None


def key(*, create: bool = False) -> vault.VaultKey:
    with _lock:
        cached = _installed.get("key")
        settings = _installed.get("settings")
        state_path = _installed.get("state_path")
    if cached is not None:
        return cached
    found = vault.resolve_key(settings, state_path, create=create)
    with _lock:
        _installed["key"] = found
    return found


def _rows() -> list[vault.Connection]:
    state = installed_state()
    if state is None:
        return []
    settings = _installed.get("settings")
    ttl = float(getattr(settings, "cache_seconds", 15) if settings is not None else 15)
    now = time.monotonic()
    with _lock:
        if (
            _snapshot["rows"] is not None
            and _snapshot["state"] is state
            and now - _snapshot["at"] < ttl
        ):
            return list(_snapshot["rows"])
    try:
        rows = [row for row in vault.all_rows(state) if row.status == "connected"]
    except Exception:
        return []
    with _lock:
        _snapshot.update(at=now, rows=rows, state=state)
    return list(rows)


def connection(name: str) -> vault.Connection | None:
    return next((row for row in _rows() if row.name == name), None)


def opened(row: vault.Connection) -> dict[str, Any]:
    try:
        return vault.unseal(key(), row)
    except vault.VaultUnavailable as exc:
        raise ConnectionUnavailable(str(exc)) from exc


def token(row: vault.Connection, fields: dict[str, Any]) -> str | None:
    from pheasant.connections import google

    try:
        if providers.signed_in(fields):
            entry = providers.BY_ID.get(row.provider)
            method = entry.sign_in() if entry else None
            if method is None or method.oauth is None:
                return str(fields.get("access_token") or "") or None
            return oauth.access_token_for(
                method.oauth, fields, persist=lambda renewed: _persist(row, renewed)
            )
        if row.provider == "google_drive":
            return google.access_token_for(fields)
        if row.provider == "microsoft_365":
            from pheasant.connections import microsoft

            return microsoft.graph_token(fields)
    except oauth.OAuthError as exc:
        raise ConnectionUnavailable(f"connection {row.name!r}: {exc}") from exc
    return providers.secret_value(row.provider, fields)


def _persist(row: vault.Connection, renewed: dict[str, Any]) -> None:
    state = installed_state()
    if state is None:
        return
    vault.put(
        state,
        key=key(),
        name=row.name,
        provider=row.provider,
        method=row.method,
        secret=renewed,
        details=row.details,
        now=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        created_by=row.created_by,
        check=row.check,
    )
    invalidate()


def is_bearer(row: vault.Connection) -> bool:
    entry = providers.BY_ID.get(row.provider)
    method = entry.sign_in() if entry else None
    return bool(row.method == "oauth" and method and method.oauth and method.oauth.git_bearer)


def secret(name: str | None) -> str | None:
    if not name:
        return None
    value = os.environ.get(name, "").strip()
    if value:
        return value
    for row in _bound(name):
        try:
            found = token(row, opened(row))
        except ConnectionUnavailable:
            continue
        if found:
            return found
    return None


def exact_secret(
    name: str, workspace_id: str, *, providers_allowed: tuple[str, ...] = ("exa",)
) -> str | None:
    state = installed_state()
    if state is None or not name:
        return None
    try:
        row = vault.get_exact(state, name, workspace_id)
    except Exception:
        return None
    if row is None or row.provider not in providers_allowed:
        return None
    try:
        return token(row, opened(row))
    except ConnectionUnavailable:
        return None


def _bound(name: str) -> list[vault.Connection]:
    rows = [row for row in _rows() if providers.bound_env(row.provider, row.details) == name]
    return sorted(rows, key=lambda row: (row.name != row.provider, row.created_at))


def environment() -> dict[str, str]:
    env = dict(os.environ)
    names = {
        bound
        for row in _rows()
        if (bound := providers.bound_env(row.provider, row.details))
        and not env.get(bound, "").strip()
    }
    for name in names:
        value = secret(name)
        if value:
            env[name] = value
    return env


def ambient(provider_id: str) -> vault.Connection | None:
    rows = [row for row in _rows() if row.provider == provider_id]
    return rows[0] if len(rows) == 1 else None


def named(
    name: str, *, providers_allowed: tuple[str, ...] | None = None
) -> tuple[vault.Connection, dict[str, Any]]:
    row = connection(name)
    if row is None:
        raise ConnectionUnavailable(
            f"no connection named {name!r} on this region: connect it from the Sources "
            "page, MCP connect_service or POST /connections"
        )
    if providers_allowed and row.provider not in providers_allowed:
        allowed = ", ".join(providers_allowed)
        raise ConnectionUnavailable(
            f"connection {name!r} is a {row.provider} connection; this source reads with {allowed}"
        )
    return row, opened(row)


def source_connection(source: Any) -> str | None:
    connector = getattr(source, "connector", None)
    value = getattr(connector, "connection", None) if connector is not None else None
    return str(value).strip() or None if value else None


def request_headers(source: Any) -> dict[str, str]:
    connector = getattr(source, "connector", None)
    headers = dict(getattr(connector, "headers", None) or {})
    name = source_connection(source)
    if not name:
        return headers
    row, secret_fields = named(name)
    value = token(row, secret_fields)
    if not value:
        return headers
    header = str(secret_fields.get("header") or "").strip() or "Authorization"
    headers[header] = f"Bearer {value}" if header.lower() == "authorization" else value
    return headers
