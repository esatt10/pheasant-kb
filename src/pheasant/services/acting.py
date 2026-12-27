from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from pheasant.persistence import prepared
from pheasant.security.authorization import _REFRESH, effective_identity, permissions
from pheasant.security.identity import (
    Identity,
    bind_identity,
    effective_principal,
    reset_identity,
)
from pheasant.services import ServiceContext

ANONYMOUS = "anonymous"
KEPT = ("principal", "method", "display_name", "subject", "tenant_id")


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


def remember(context: ServiceContext, principal: str | None, always_on: bool | None = None) -> str:
    who = person(principal)
    identity = effective_identity()
    kept: dict[str, Any] = {}
    if identity is not None:
        kept = {name: getattr(identity, name) for name in KEPT}
        kept["roles"] = list(identity.roles)
        kept["permissions"] = sorted(permissions(identity))
    prepared.keep_person(context.state, context.config.knowledge_base_id, who, kept, always_on)
    return who


def identity_of(context: ServiceContext, principal: str) -> Identity | None:
    row = prepared.person_row(context.state, context.config.knowledge_base_id, principal)
    if row is None:
        raise AccessLost(principal)
    kept = json.loads(row["identity_json"] or "{}")
    service = _enforcing(context)
    if not kept:
        if service is not None:
            raise AccessLost(principal)
        return None
    identity = Identity(
        **{name: str(kept.get(name) or "") for name in KEPT},
        roles=tuple(kept.get("roles") or ()),
        permissions=tuple(kept.get("permissions") or ()),
        client_name="works later for this person",
    )
    current = service.refresh_identity(identity) if service is not None else identity
    if current is None or not permissions(current):
        raise AccessLost(principal)
    return current


@contextmanager
def as_person(context: ServiceContext, principal: str) -> Iterator[str]:
    identity = identity_of(context, principal)
    if identity is None:
        yield principal
        return
    token, refresh = bind_identity(identity), _REFRESH.set(None)
    try:
        yield principal
    finally:
        _REFRESH.reset(refresh)
        reset_identity(token)
