"""Offboarding: a person whose access is withdrawn loses it everywhere at once.

A grant (``services/access.py``) says what someone *may* do; this says that a
person may do nothing, whatever a grant, a role assignment or a token's roles
say. It is one row of kind ``disabled`` in ``access_grants`` under the
configured knowledge base, naming the person by sign-in address, object id or
both, and ``IdentityService._current_grant`` refuses every credential that
names them: a session, a personal key, an MCP OAuth token, a raw Entra token
and a linked Slack or Teams account alike. Every replica reads it within
``access_grants.SNAPSHOT_SECONDS``, and what the person already holds is
revoked in the same step (:func:`withdraw`), so a key minted yesterday does not
outlive the decision.

Three things write the row:

* an Admin, from Admin -> Access, ``POST /access/disabled`` or MCP
  ``offboarding`` (``services/offboarding.py``);
* the SCIM sync (``security/idp.py``), for an account the directory marks
  ``active: false``, when ``security.idp.disable_inactive_users`` is on. Such
  a row is lifted again when the directory says the account is active;
* the account check (:func:`run_account_check`), every
  ``security.entra.account_check_minutes``, which asks Microsoft Graph whether
  each home-tenant person holding a live credential still has an enabled
  account. A disabled or deleted account is withdrawn; a row the check wrote is
  lifted when Graph says the account is enabled again. It needs Graph's
  ``User.Read.All`` application permission on the region's managed identity.

A row an Admin wrote is lifted only by an Admin: the directory saying an
account is active again does not overrule a person's decision.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from pheasant.persistence import access_grants, audit_rows, auth_tokens

logger = logging.getLogger(__name__)

#: ``granted_by`` of a row the identity provider's own state wrote.
SCIM = "idp:scim"
GRAPH = "idp:entra"
DIRECTORY = (SCIM, GRAPH)
GRAPH_RESOURCE = "https://graph.microsoft.com"
_LAST_CHECK: dict[str, float] = {}


def key_for(email: str = "", subject: str = "") -> str:
    """The row key: the sign-in address when there is one, else the object id."""

    email = str(email or "").strip().lower()
    return email or f"sub:{str(subject or '').strip()}"


def _public(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "key": key_for(row.get("email") or "", row.get("subject") or ""),
        "email": row.get("email"),
        "subject": row.get("subject"),
        "display_name": row.get("display_name"),
        "disabled_by": row.get("granted_by"),
        "source": "directory" if row.get("granted_by") in DIRECTORY else "admin",
        "disabled_at": row.get("created_at"),
    }


def withdrawn(state: Any, kb_id: str) -> list[dict[str, Any]]:
    """Every person whose access is withdrawn, oldest first."""

    rows = [
        row for row in access_grants.rows(state, kb_id) if row["kind"] == access_grants.DISABLED
    ]
    return [_public(row) for row in sorted(rows, key=lambda row: str(row.get("created_at")))]


def find(state: Any, kb_id: str, person: str) -> dict[str, Any] | None:
    """The row naming ``person`` (an address, an object id, or a row key)."""

    wanted = str(person or "").strip().lower()
    for row in withdrawn(state, kb_id):
        names = {row["key"], str(row.get("email") or "").lower(), str(row.get("subject") or "")}
        if wanted and wanted in {name.lower() for name in names if name}:
            return row
    return None


def withdraw(
    state: Any,
    kb_id: str,
    *,
    email: str = "",
    subject: str = "",
    display_name: str = "",
    by: str,
    actor: str | None = None,
    method: str = "idp",
    via: str = "internal",
) -> dict[str, Any]:
    """Withdraw a person's access and revoke every credential they hold."""

    email = str(email or "").strip().lower()
    subject = str(subject or "").strip()
    if not email and not subject:
        raise ValueError("name the person by sign-in address or object id")
    key = key_for(email, subject)
    row = access_grants.upsert(
        state,
        kb_id=kb_id,
        kind=access_grants.DISABLED,
        tenant_id="",
        key=key,
        role=None,
        granted_by=by,
        subject=subject or None,
        email=email or None,
        display_name=display_name or None,
    )
    revoked = auth_tokens.revoke_person(
        state, principals=(email,) if email else (), subject=subject
    )
    audit_rows.append(
        state,
        action="access.disabled",
        entity_type="person",
        entity_id=key,
        knowledge_base=kb_id,
        details={"by": by, "credentials_revoked": revoked},
        actor=actor or by,
        method=method,
        via=via,
    )
    logger.warning("access withdrawn: person=%s by=%s credentials=%d", key, by, revoked)
    return {**_public(row), "credentials_revoked": revoked}


def restore(
    state: Any,
    kb_id: str,
    row: dict[str, Any],
    *,
    by: str,
    actor: str | None = None,
    method: str = "idp",
    via: str = "internal",
) -> bool:
    """Lift a withdrawal. The person signs in again; nothing they held comes back."""

    removed = access_grants.delete(state, kb_id, row["id"])
    if removed:
        audit_rows.append(
            state,
            action="access.enabled",
            entity_type="person",
            entity_id=row["key"],
            knowledge_base=kb_id,
            details={"by": by, "was_disabled_by": row.get("disabled_by")},
            actor=actor or by,
            method=method,
            via=via,
        )
        logger.warning("access restored: person=%s by=%s", row["key"], by)
    return removed


def reconcile_directory(state: Any, kb_id: str, users: dict[str, bool]) -> dict[str, int]:
    """Apply a SCIM ``/Users`` reading: withdraw the inactive, lift the SCIM's own rows."""

    current = {row["key"]: row for row in withdrawn(state, kb_id)}
    disabled = restored = 0
    for name, active in sorted(users.items()):
        key = key_for(name)
        row = current.get(key)
        if not active and row is None:
            withdraw(state, kb_id, email=name, by=SCIM)
            disabled += 1
        elif active and row is not None and row.get("disabled_by") == SCIM:
            restored += restore(state, kb_id, row, by=SCIM)
    return {"disabled": disabled, "restored": restored}


def _graph_account_enabled(subject: str, token: str) -> bool:
    """Whether Graph says the account is enabled; the single network hop.

    A deleted account (404) is not enabled. Any other refusal raises, so a
    missing permission stops the pass rather than withdrawing everyone.
    """

    url = (
        f"{GRAPH_RESOURCE}/v1.0/users/{urllib.parse.quote(subject, safe='')}?$select=accountEnabled"
    )
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "Authorization": f"Bearer {token}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
            return bool(json.loads(response.read().decode("utf-8")).get("accountEnabled"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise


def run_account_check(
    config: Any, state: Any, *, lookup: Any = None, force: bool = False
) -> dict[str, Any] | None:
    """Ask Graph about every home-tenant person holding a credential, when due.

    Returns ``None`` when the check is off or not yet due. Never raises: a
    failure (no identity, no Graph permission) is logged and reported, and
    withdraws nobody.
    """

    settings = config.security.entra
    minutes = int(getattr(settings, "account_check_minutes", 0) or 0)
    if minutes <= 0 or not (settings.enabled and settings.tenant_id):
        return None
    kb_id = str(config.knowledge_base_id)
    now = time.monotonic()
    if not force and now - _LAST_CHECK.get(kb_id, -1e12) < minutes * 60:
        return None
    _LAST_CHECK[kb_id] = now
    try:
        if lookup is None:
            from pheasant.security import entra

            token = entra.managed_identity_token(
                GRAPH_RESOURCE, settings.federated_identity_client_id or None
            )

            def lookup(subject: str) -> bool:
                return _graph_account_enabled(subject, token)

        current = {row["key"]: row for row in withdrawn(state, kb_id)}
        disabled = restored = checked = 0
        home = str(settings.tenant_id)
        for person in auth_tokens.live_people(state):
            if not person["subject"] or person["tenant_id"] not in {"", home}:
                continue
            checked += 1
            if not lookup(person["subject"]):
                withdraw(
                    state, kb_id, email=person["principal"], subject=person["subject"], by=GRAPH
                )
                disabled += 1
        for row in current.values():
            if row.get("disabled_by") == GRAPH and row.get("subject") and lookup(row["subject"]):
                restored += restore(state, kb_id, row, by=GRAPH)
    except Exception as exc:  # noqa: BLE001 -- the beat survives; nobody is withdrawn on a failure
        logger.warning("account check failed (no access was withdrawn): %s", exc)
        return {"error": str(exc)}
    return {"checked": checked, "disabled": disabled, "restored": restored}
