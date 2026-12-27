from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from typing import Any

from pheasant.connections import vault
from pheasant.persistence import workspace_scope

CLAIM_SECONDS = 45.0
WAIT_SECONDS = 20.0
POLL_SECONDS = 0.25
UNCERTAIN = "uncertain"


class RefreshUnavailable(RuntimeError): ...


class ConnectionChanged(RefreshUnavailable): ...


class RefreshUncertain(RefreshUnavailable): ...


def _where() -> str:
    return "workspace_id=? AND name=? AND status='connected' AND sealed=?"


def _identity(row: vault.Connection) -> tuple[Any, ...]:
    return row.workspace_id, row.name, row.sealed


def _claim(state: Any, row: vault.Connection, owner: str) -> dict[str, Any] | None:
    now = time.time()
    with workspace_scope.pool():
        found = state.execute_returning(
            "UPDATE connections SET refresh_owner=?, refresh_until=?, refresh_state='refreshing' "
            f"WHERE {_where()} AND refresh_state IS DISTINCT FROM ? "
            "AND (refresh_until IS NULL OR refresh_until < ?) "
            "RETURNING refresh_state",
            (owner, now + CLAIM_SECONDS, *_identity(row), UNCERTAIN, now),
        )
    return dict(found[0]) if found else None


def _lapsed(state: Any, row: vault.Connection) -> bool:
    with workspace_scope.pool():
        found = state.rows(
            "SELECT refresh_state, refresh_until FROM connections WHERE " + _where(),
            _identity(row),
        )
    if not found:
        return False
    if found[0]["refresh_state"] == UNCERTAIN:
        return True
    until = found[0]["refresh_until"]
    return found[0]["refresh_state"] == "refreshing" and until is not None and until < time.time()


def _settle(state: Any, row: vault.Connection, owner: str, outcome: str | None) -> None:
    with workspace_scope.pool():
        state.execute(
            "UPDATE connections SET refresh_owner=NULL, refresh_until=NULL, refresh_state=? "
            f"WHERE {_where()} AND refresh_owner=?",
            (outcome, *_identity(row), owner),
        )


def store(
    state: Any,
    row: vault.Connection,
    owner: str,
    *,
    key: vault.VaultKey,
    secret: dict[str, Any],
    now: str,
    version: int,
) -> bool:
    sealed = vault.seal_for(key, row, secret, version=version)
    with workspace_scope.pool():
        found = state.execute_returning(
            "UPDATE connections SET sealed=?, key_id=?, updated_at=?, refresh_owner=NULL, "
            f"refresh_until=NULL, refresh_state=NULL WHERE {_where()} AND refresh_owner=? "
            "RETURNING name",
            (sealed, key.key_id, now, *_identity(row), owner),
        )
    return bool(found)


def renewed(
    state: Any,
    row: vault.Connection,
    *,
    key: vault.VaultKey,
    single_use: bool,
    version: int,
    redeem: Callable[[dict[str, Any]], dict[str, Any]],
    usable: Callable[[dict[str, Any]], bool],
) -> dict[str, Any]:
    owner = uuid.uuid4().hex
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        if single_use and _lapsed(state, row):
            raise RefreshUncertain(
                "an earlier renewal of this sign-in never finished, so its token may already "
                "be spent; sign in again"
            )
        if _claim(state, row, owner):
            return _redeem(state, row, owner, key, single_use, version, redeem)
        latest = vault.get_exact(state, row.name, row.workspace_id)
        if latest is None:
            raise ConnectionChanged("the connection was removed")
        if latest.sealed != row.sealed:
            fields = vault.unseal(key, latest)
            if usable(fields):
                return fields
            row = latest
            continue
        if time.monotonic() > deadline:
            raise RefreshUnavailable("another process is still renewing this sign-in; retry")
        time.sleep(POLL_SECONDS)


def _redeem(
    state: Any,
    row: vault.Connection,
    owner: str,
    key: vault.VaultKey,
    single_use: bool,
    version: int,
    redeem: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    held = vault.unseal(key, row)
    try:
        fields = redeem(held)
    except Exception as exc:
        rejected = bool(getattr(exc, "rejected", False))
        _settle(state, row, owner, UNCERTAIN if single_use and not rejected else None)
        raise
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        kept = store(state, row, owner, key=key, secret=fields, now=now, version=version)
    except Exception as exc:
        if fields.get("refresh_token") == held.get("refresh_token"):
            return fields
        raise RefreshUncertain(
            "the renewed sign-in could not be saved, so it was not used"
        ) from exc
    if not kept:
        raise ConnectionChanged("the connection was removed or replaced while it was renewed")
    return fields
