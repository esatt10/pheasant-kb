from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import replace
from typing import Any

from pheasant.security import workers
from pheasant.security.identity import (
    LOCAL_SESSION,
    Identity,
    bind_identity,
    current_identity,
    reset_identity,
)

logger = logging.getLogger("pheasant.authorization")

ROLE_PERMISSIONS = {
    "Reader": frozenset({"knowledge.use", "keys.self"}),
    "Contributor": frozenset(
        {
            "knowledge.use",
            "keys.self",
            "sources.manage",
            "artifacts.manage",
            "tuning.manage",
            "evaluation.manage",
            "settings.manage",
            "jobs.manage",
        }
    ),
    "Admin": frozenset(
        {
            "knowledge.use",
            "keys.self",
            "sources.manage",
            "artifacts.manage",
            "tuning.manage",
            "evaluation.manage",
            "settings.manage",
            "jobs.manage",
            "security.manage",
            "infrastructure.manage",
        }
    ),
}
_REFRESH: ContextVar[Callable[[Identity], Identity | None] | None] = ContextVar(
    "pheasant_identity_refresh", default=None
)


class PermissionDenied(ValueError):
    status = 403
    code = "PERMISSION_DENIED"
    retryable = False

    def __init__(self, permission: str):
        self.permission = permission
        super().__init__(f"permission required: {permission}")

    def as_dict(self) -> dict[str, Any]:
        return {
            "error": str(self),
            "code": self.code,
            "status": self.status,
            "retryable": False,
            "permission": self.permission,
        }


def told(refusal: Exception) -> str:
    if not isinstance(refusal, PermissionDenied):
        return str(refusal)
    role = next((r for r, held in ROLE_PERMISSIONS.items() if refusal.permission in held), "Admin")
    return f"That needs the {role} role here. An Admin can give it to you."


class NobodyActing(PermissionDenied):
    code = "NOBODY_ACTING"

    def __init__(self, permission: str):
        super().__init__(permission)
        self.args = (f"nobody is signed in for this work, so it has no rights: {permission}",)


def permissions(identity: Identity | None) -> frozenset[str]:
    if identity is None:
        return frozenset()
    granted = frozenset().union(*(ROLE_PERMISSIONS.get(r, frozenset()) for r in identity.roles))
    return granted if identity.permissions is None else granted.intersection(identity.permissions)


def effective_identity() -> Identity | None:
    identity = current_identity()
    refresh = _REFRESH.get()
    return refresh(identity) if identity is not None and refresh is not None else identity


def allowed(permission: str) -> bool:
    if current_identity() is None:
        return workers.may(permission)
    return permission in permissions(effective_identity())


def require_permission(permission: str) -> None:
    if not allowed(permission):
        identity = current_identity()
        logger.warning(
            "denied principal=%s token=%s permission=%s",
            identity.principal if identity else "-",
            identity.token_id if identity else "-",
            permission,
        )
        raise (NobodyActing if identity is None else PermissionDenied)(permission)


def require_builder() -> None:
    identity = current_identity()
    if identity is None or identity.method != LOCAL_SESSION:
        require_permission("sources.manage")


@contextmanager
def granted(permission: str):
    identity = current_identity()
    if allowed(permission):
        yield
        return
    if identity is None:
        raise NobodyActing(permission)
    held = permissions(effective_identity()) | {permission}
    raised = replace(identity, roles=tuple(ROLE_PERMISSIONS), permissions=tuple(sorted(held)))
    token = bind_identity(raised)
    refresh = _REFRESH.set(None)
    try:
        yield
    finally:
        _REFRESH.reset(refresh)
        reset_identity(token)


def scoped_principal(asserted: str | None, groups: list[str] | None = None):
    identity = current_identity()
    if identity is not None:
        return identity.principal, []
    return asserted, groups


def background_target(fn: Callable[..., Any]) -> Callable[..., Any]:
    context = copy_context()
    return lambda *args, **kwargs: context.run(fn, *args, **kwargs)


def require_configuration_change(current: dict, candidate: dict) -> None:
    if allowed("security.manage"):
        return
    safe = (
        "assistant.retrieval",
        "assistant.workflow_options",
        "assistant.workflow",
        "assistant.max_context_chunks",
        "assistant.max_facts",
        "assistant.max_output_tokens",
        "search.ranking",
        "tuning",
        "evaluation",
        "artifacts.learning",
        "memory",
    )

    def compare(before, after, prefix=""):
        if before == after:
            return
        if isinstance(before, dict) or isinstance(after, dict):
            before = before if isinstance(before, dict) else {}
            after = after if isinstance(after, dict) else {}
            for key in before.keys() | after.keys():
                compare(before.get(key), after.get(key), f"{prefix}.{key}".lstrip("."))
            return
        if isinstance(before, list) or isinstance(after, list):
            before = before if isinstance(before, list) else []
            after = after if isinstance(after, list) else []
            for index in range(max(len(before), len(after))):
                compare(
                    before[index] if index < len(before) else None,
                    after[index] if index < len(after) else None,
                    f"{prefix}.{index}",
                )
            return
        field = prefix.rsplit(".", 1)[-1]
        protected = field in {
            "provider",
            "credentials",
            "connection",
            "api_key",
            "secret",
            "command",
        }
        protected = protected or field.endswith(("_env", "_url", "_path", "_token", "_endpoint"))
        if not protected and any(prefix == p or prefix.startswith(p + ".") for p in safe):
            return
        raise PermissionDenied("security.manage")

    compare(current, candidate)
