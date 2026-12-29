from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import prepared, workspace_scope
from pheasant.security import workers
from pheasant.security.authorization import _REFRESH, effective_identity, permissions
from pheasant.security.identity import (
    API_TOKEN,
    EXTENSION_OAUTH,
    MCP_OAUTH,
    PERSONAL_KEY,
    SHARED_TOKEN_PRINCIPAL,
    Identity,
    bind_identity,
    effective_principal,
    reset_identity,
)
from pheasant.services import ServiceContext

ANONYMOUS = "anonymous"
KEPT = ("principal", "method", "display_name", "subject", "tenant_id")
APPS = (MCP_OAUTH, EXTENSION_OAUTH)
RECHECK_SECONDS = 2.0


class AccessLost(RuntimeError):
    def __init__(self, principal: str) -> None:
        self.principal = principal
        super().__init__(f"{principal} no longer has access here")


def person(principal: str | None) -> str:
    return effective_principal(principal) or ANONYMOUS


def asserted(who: str) -> str | None:
    return None if who == ANONYMOUS else who


def _enforcing(context: ServiceContext) -> Any:
    from pheasant.services.identity import IdentityService

    found = IdentityService(context.config, context.state)
    return found if found.enforcing else None


def _shared_key_mark(context: ServiceContext, principal: str) -> str | None:
    settings = context.config.security.api_auth
    name = str(settings.token_env or "")
    if principal != SHARED_TOKEN_PRINCIPAL:
        name = principal.removeprefix("api-token:")
        if name not in settings.role_tokens:
            return None
    value = os.environ.get(name, "").strip() if name else ""
    if not value:
        return None
    return hmac.new(value.encode(), b"pheasant saved work", hashlib.sha256).hexdigest()


def _token(context: ServiceContext, token_id: str) -> dict[str, Any] | None:
    rows = context.state.rows(
        "SELECT kind, principal, revoked_at, expires_at, data_json FROM auth_tokens WHERE id=?",
        (token_id,),
    )
    return dict(rows[0]) if rows else None


def _credential(context: ServiceContext, identity: Identity) -> dict[str, Any]:
    if identity.method == API_TOKEN:
        return {"mark": _shared_key_mark(context, identity.principal)}
    if identity.method == PERSONAL_KEY:
        return {"token_id": identity.token_id}
    if identity.method in APPS and identity.token_id:
        held = _token(context, identity.token_id)
        family = json.loads((held or {}).get("data_json") or "{}").get("family")
        return {"family": family} if family else {}
    return {}


def _still_held(context: ServiceContext, kept: dict[str, Any]) -> bool:
    method, principal = str(kept.get("method") or ""), str(kept.get("principal") or "")
    if method == API_TOKEN:
        now_marked = _shared_key_mark(context, principal)
        return bool(now_marked) and kept.get("mark") in (None, now_marked)
    if method == PERSONAL_KEY:
        now = datetime.now(UTC).isoformat()
        if kept.get("token_id"):
            held = _token(context, str(kept["token_id"]))
            return bool(
                held
                and not held["revoked_at"]
                and (not held["expires_at"] or str(held["expires_at"]) > now)
            )
        return bool(
            context.state.rows(
                "SELECT 1 AS one FROM auth_tokens WHERE kind='personal' AND principal=? "
                "AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at>?) LIMIT 1",
                (principal, now),
            )
        )
    if method in APPS and kept.get("family"):
        return bool(
            context.state.rows(
                "SELECT 1 AS one FROM auth_tokens WHERE kind IN ('oauth_access','oauth_refresh') "
                "AND revoked_at IS NULL AND data_json::jsonb->>'family'=? LIMIT 1",
                (str(kept["family"]),),
            )
        )
    return True


def sign_in(context: ServiceContext) -> dict[str, Any]:
    identity = effective_identity()
    if identity is None:
        return {}
    return {
        **{name: getattr(identity, name) for name in KEPT},
        "roles": list(identity.roles),
        "permissions": sorted(permissions(identity)),
        **_credential(context, identity),
    }


def remember(context: ServiceContext, principal: str | None, always_on: bool | None = None) -> str:
    who = person(principal)
    kept = sign_in(context)
    prepared.keep_person(context.state, context.config.knowledge_base_id, who, kept, always_on)
    return who


def identity_of(
    context: ServiceContext, principal: str, kept: dict[str, Any] | None = None
) -> Identity | None:
    if principal.startswith("workspace-agent:"):
        from pheasant.services import workspace_agent

        return workspace_agent.identity(context, principal)
    if not kept:
        row = prepared.person_row(context.state, context.config.knowledge_base_id, principal)
        kept = json.loads(row["identity_json"] or "{}") if row is not None else {}
    service = _enforcing(context)
    if not kept:
        if service is not None:
            raise AccessLost(principal)
        return None
    if str(kept.get("principal") or "") != principal and kept.get("method") != API_TOKEN:
        raise AccessLost(principal)
    identity = Identity(
        **{name: str(kept.get(name) or "") for name in KEPT},
        roles=tuple(kept.get("roles") or ()),
        permissions=tuple(kept.get("permissions") or ()),
        client_name="works later for this person",
    )
    if service is None:
        return identity
    current = service.refresh_identity(identity) if _still_held(context, kept) else None
    if current is None or not permissions(current):
        raise AccessLost(principal)
    return current


def _follow(
    context: ServiceContext, principal: str, kept: dict[str, Any] | None, first: Identity
) -> Callable[[Identity], Identity | None]:
    held: dict[str, Any] = {"identity": first, "at": time.monotonic()}

    def refresh(_identity: Identity) -> Identity | None:
        if time.monotonic() - held["at"] >= RECHECK_SECONDS:
            try:
                held["identity"] = identity_of(context, principal, kept)
            except AccessLost:
                held["identity"] = None
            held["at"] = time.monotonic()
        return held["identity"]

    return refresh


class Access:
    def __init__(self, context: ServiceContext, principal: str, kept: dict[str, Any]) -> None:
        self._context, self._principal, self._kept = context, principal, kept
        self._held: tuple[float, bool] | None = None

    def still_here(self) -> bool:
        now = time.monotonic()
        if self._held is None or now - self._held[0] >= RECHECK_SECONDS:
            try:
                identity_of(self._context, self._principal, self._kept)
                self._held = (now, True)
            except AccessLost:
                self._held = (now, False)
        return self._held[1]


@contextmanager
def as_person(
    context: ServiceContext, principal: str, kept: dict[str, Any] | None = None
) -> Iterator[str]:
    identity = identity_of(context, principal, kept)
    if identity is None:
        yield principal
        return
    token = bind_identity(identity)
    refresh = _REFRESH.set(_follow(context, principal, kept, identity))
    try:
        with workspace_scope.as_principal(identity.principal):
            yield principal
    finally:
        _REFRESH.reset(refresh)
        reset_identity(token)


@contextmanager
def for_job(
    context: ServiceContext, principal: str, kept: dict[str, Any] | None = None
) -> Iterator[bool]:
    with ExitStack() as held:
        try:
            held.enter_context(as_person(context, principal, kept))
        except AccessLost:
            held.enter_context(workers.act_as(workers.AGENT_JOBS))
            still_here = False
        else:
            still_here = True
        yield still_here
