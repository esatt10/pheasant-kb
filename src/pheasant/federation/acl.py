"""Delegated per-user live ACL filtering and fast-profile deadline constants (§6)."""

from __future__ import annotations

from typing import Any

FAST_OVERALL_SECONDS = 2.0
FAST_LIVE_SECONDS = 0.9


def caller_cache_scope() -> str:
    """Include caller principal & groups in live cache keys so users never share cached hits."""
    from pheasant.security.identity import current_identity

    identity = current_identity()
    if identity is None:
        return "anon"
    groups = ",".join(sorted(str(g) for g in (identity.groups or ())))
    return f"{identity.tenant_id}:{identity.principal}:{groups}"


def filter_live_hits(hits: list[dict[str, Any]], *, acl_check: bool = True) -> list[dict[str, Any]]:
    """Filter live hits carrying ACL/permission metadata against the calling Identity."""
    if not acl_check or not hits:
        return hits
    if not any(
        (hit.get("acl") or hit.get("permissions") or (hit.get("metadata") or {}).get("acl"))
        is not None
        for hit in hits
    ):
        return hits
    import json

    from pheasant.security.acl import is_allowed, principal_identities
    from pheasant.security.identity import current_identity

    identity = current_identity()
    principal = identity.principal if identity else None
    groups = list(identity.groups or ()) if identity else []
    identities = principal_identities(principal, groups, None)
    kept = []
    for hit in hits:
        acl = hit.get("acl") or hit.get("permissions") or (hit.get("metadata") or {}).get("acl")
        if acl is None:
            kept.append(hit)
            continue
        if isinstance(acl, dict) and "allowed_principals" in acl:
            allowed = {str(x).lower() for x in (acl.get("allowed_principals") or ())}
            who = {str(principal).lower()} if principal else set()
            who.update(str(g).lower() for g in groups)
            if allowed & who:
                kept.append(hit)
            continue
        acl_json = json.dumps(acl) if isinstance(acl, dict) else str(acl)
        if is_allowed(acl_json, identities, default_public=True):
            kept.append(hit)
    return kept


def resolve_delegated_headers(source: Any) -> dict[str, str]:
    """Resolve the calling user's own credential for ``auth_mode='delegated'`` sources.

    Never falls back to a shared/admin credential when a caller has not connected
    their own account; raises ``LiveCallFailed(outcome='auth_required')`` instead.
    """
    from pheasant.federation import client
    from pheasant.security.identity import current_identity

    settings = client.settings_of(source)
    if getattr(settings, "auth_mode", "shared") != "delegated":
        return client.headers_of(source)
    identity = current_identity()
    if identity is None or not identity.is_person or not identity.principal:
        raise client.LiveCallFailed(
            "delegated live source requires a signed-in person", outcome="auth_required"
        )
    # Look up a connection scoped to this caller's principal when present.
    from pheasant import connections

    name = connections.source_connection(source)
    if not name:
        raise client.LiveCallFailed(
            "no personal connection configured for this live source", outcome="auth_required"
        )
    try:
        meta, secret = connections.named(name)
        owner = str((meta or {}).get("owner_principal") or (meta or {}).get("created_by") or "")
        if owner and owner.lower() != identity.principal.lower():
            raise client.LiveCallFailed(
                f"connect your own {source.name} account to query it", outcome="auth_required"
            )
        token = str((secret or {}).get("token") or (secret or {}).get("access_token") or "")
        if not token:
            raise client.LiveCallFailed(
                "personal connection missing access token", outcome="auth_required"
            )
        return {"Authorization": f"Bearer {token}"}
    except client.LiveCallFailed:
        raise
    except Exception as exc:
        raise client.LiveCallFailed(str(exc), outcome="auth_required") from exc
