"""Offboarding, as an Admin sees it: disabled people and how long a session lasts.

``security/offboarding.py`` is the mechanism (a ``disabled`` row that every
credential is refused against, written by an Admin or by the identity
provider). This is the operation both surfaces expose: ``GET``/``POST
/access/disabled``, ``DELETE /access/disabled/{person}``, ``GET``/``PUT
/access/sessions`` and MCP ``offboarding``; Admin -> Access in the web UI.

Disabling is an Admin's (``security.manage``), needs Microsoft sign-in on
(people only exist when they sign in), and refuses the caller's own account
and, unless the caller is an operator admin, an admin the deployment pinned in
``role_assignments``: a granted Admin cannot lock out the people who run the
region. What the person watched is paused, as a revoked grant's is.

The session policy is one ``region_settings`` row that can only *shorten*
what the configuration allows (``security.entra.session_hours`` and
``session_idle_minutes``): every replica reads it within
:data:`POLICY_SECONDS`, and a session older than the limit, or idle longer
than the idle limit, stops working on its next use.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime
from typing import Any

from pheasant.security import offboarding
from pheasant.security.authorization import require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext
from pheasant.services.errors import (
    AccessGrantNotFound,
    IdentityNotConfigured,
    InvalidRequest,
    OperatorRequired,
)

SECTION = "session_policy"
#: How long a process trusts its copy of the session policy.
POLICY_SECONDS = 15.0
_POLICY: dict[str, tuple[float, dict[str, int]]] = {}
_LOCK = threading.Lock()


def _require(context: ServiceContext) -> Any:
    require_permission("security.manage")
    settings = context.config.security.entra
    if not (settings.enabled and settings.tenant_id and settings.client_id):
        raise IdentityNotConfigured()
    return settings


def _actor() -> tuple[str, str]:
    identity = current_identity()
    if identity is None:
        return "local", "local"
    return identity.principal, identity.method


def _channel() -> str:
    from pheasant.telemetry.usage import current_channel

    return current_channel()


# -- the session policy ------------------------------------------------------


def _overlay(state: Any, kb_id: str) -> dict[str, Any]:
    rows = state.rows(
        "SELECT data_json, updated_at, updated_by FROM region_settings WHERE kb_id=? AND section=?",
        (kb_id, SECTION),
    )
    if not rows:
        return {}
    row = dict(rows[0])
    data = json.loads(row.get("data_json") or "{}")
    return {**data, "updated_at": row.get("updated_at"), "updated_by": row.get("updated_by")}


def session_limits(state: Any, kb_id: str, settings: Any) -> dict[str, int]:
    """The limits in force: ``hours`` and ``idle_minutes`` (0 is no idle limit)."""

    now = time.monotonic()
    with _LOCK:
        cached = _POLICY.get(kb_id)
        if cached and cached[0] > now:
            overlay = cached[1]
        else:
            overlay = None
    if overlay is None:
        try:
            data = _overlay(state, kb_id)
        except Exception:  # noqa: BLE001 -- the configuration's limits still hold
            data = {}
        overlay = {
            key: int(data[key])
            for key in ("session_hours", "session_idle_minutes")
            if isinstance(data.get(key), int)
        }
        with _LOCK:
            _POLICY[kb_id] = (now + POLICY_SECONDS, overlay)
    hours = max(1, int(settings.session_hours))
    idle = max(0, int(getattr(settings, "session_idle_minutes", 0) or 0))
    if overlay.get("session_hours"):
        hours = min(hours, overlay["session_hours"])
    if overlay.get("session_idle_minutes"):
        idle = (
            overlay["session_idle_minutes"]
            if not idle
            else min(idle, overlay["session_idle_minutes"])
        )
    return {"hours": hours, "idle_minutes": idle}


def _forget_policy() -> None:
    with _LOCK:
        _POLICY.clear()


def describe_sessions(context: ServiceContext) -> dict[str, Any]:
    settings = _require(context)
    kb_id = context.config.knowledge_base_id
    overlay = _overlay(context.state, kb_id)
    limits = session_limits(context.state, kb_id, settings)
    return {
        "session_hours": limits["hours"],
        "session_idle_minutes": limits["idle_minutes"],
        "ceiling": {
            "session_hours": int(settings.session_hours),
            "session_idle_minutes": int(getattr(settings, "session_idle_minutes", 0) or 0),
        },
        "account_check_minutes": int(getattr(settings, "account_check_minutes", 0) or 0),
        "directory_sync": bool(
            context.config.security.idp.enabled
            and context.config.security.idp.disable_inactive_users
        ),
        "updated_at": overlay.get("updated_at"),
        "updated_by": overlay.get("updated_by"),
    }


def set_sessions(
    context: ServiceContext,
    *,
    session_hours: int | None = None,
    session_idle_minutes: int | None = None,
) -> dict[str, Any]:
    """Shorten how long a session lasts. ``0`` returns a limit to the configuration's."""

    settings = _require(context)
    kb_id = context.config.knowledge_base_id
    ceiling_hours = int(settings.session_hours)
    ceiling_idle = int(getattr(settings, "session_idle_minutes", 0) or 0)
    current = {
        key: value
        for key, value in _overlay(context.state, kb_id).items()
        if key in {"session_hours", "session_idle_minutes"}
    }
    if session_hours is not None:
        hours = int(session_hours)
        if hours and not 1 <= hours <= ceiling_hours:
            raise InvalidRequest(
                f"session_hours is 1 to {ceiling_hours} (the configuration's limit), or 0"
            )
        current["session_hours"] = hours
    if session_idle_minutes is not None:
        idle = int(session_idle_minutes)
        top = ceiling_idle or ceiling_hours * 60
        if idle and not 10 <= idle <= top:
            raise InvalidRequest(f"session_idle_minutes is 10 to {top}, or 0")
        current["session_idle_minutes"] = idle
    actor, method = _actor()
    now = datetime.now(UTC).isoformat(timespec="seconds")
    context.state.execute(
        "INSERT INTO region_settings(kb_id, section, data_json, updated_at, updated_by) "
        "VALUES(?,?,?,?,?) ON CONFLICT(kb_id, section) DO UPDATE SET "
        "data_json=excluded.data_json, updated_at=excluded.updated_at, "
        "updated_by=excluded.updated_by",
        (kb_id, SECTION, json.dumps(current, sort_keys=True), now, actor),
    )
    _forget_policy()
    from pheasant.persistence import audit_rows

    audit_rows.append(
        context.state,
        action="access.sessions_changed",
        entity_type="setting",
        entity_id=SECTION,
        knowledge_base=kb_id,
        details=current,
        actor=actor,
        method=method,
        via=_channel(),
    )
    return describe_sessions(context)


# -- disabled people ---------------------------------------------------------


def list_disabled(context: ServiceContext) -> dict[str, Any]:
    _require(context)
    people = offboarding.withdrawn(context.state, context.config.knowledge_base_id)
    return {"people": people, "count": len(people), "sessions": describe_sessions(context)}


def _is_self(person: str) -> bool:
    identity = current_identity()
    if identity is None or not identity.is_person:
        return False
    wanted = person.strip().lower()
    return wanted in {identity.principal.lower(), identity.subject.lower()} - {""}


def disable_person(
    context: ServiceContext, *, person: str, display_name: str | None = None
) -> dict[str, Any]:
    """Withdraw one person's access: every credential refused, every one revoked."""

    settings = _require(context)
    person = str(person or "").strip()
    if not person:
        raise InvalidRequest("name the person by sign-in address or object id")
    if _is_self(person):
        raise InvalidRequest("you cannot disable your own account; ask another Admin")
    from pheasant.services.usage import is_operator

    pinned = settings.role_assignments or {}
    if person in pinned and not is_operator(context.config):
        raise OperatorRequired("disable an admin the deployment pinned")
    email, subject = (person.lower(), "") if "@" in person else ("", person)
    actor, method = _actor()
    result = offboarding.withdraw(
        context.state,
        context.config.knowledge_base_id,
        email=email,
        subject=subject,
        display_name=display_name or "",
        by=actor,
        actor=actor,
        method=method,
        via=_channel(),
    )
    from pheasant.services import watch_notices

    for who in {email, subject} - {""}:
        watch_notices.pause_principal(context, who)
    return {"status": "disabled", **result}


def enable_person(context: ServiceContext, *, person: str) -> dict[str, Any]:
    """Lift a withdrawal. The person signs in again; revoked keys stay revoked."""

    _require(context)
    kb_id = context.config.knowledge_base_id
    row = offboarding.find(context.state, kb_id, person)
    if row is None:
        raise AccessGrantNotFound(str(person))
    actor, method = _actor()
    offboarding.restore(
        context.state, kb_id, row, by=actor, actor=actor, method=method, via=_channel()
    )
    from pheasant.services import watch_notices

    for who in {str(row.get("email") or ""), str(row.get("subject") or "")} - {""}:
        watch_notices.resume_principal(context, who)
    return {"status": "enabled", "key": row["key"], "email": row.get("email")}
