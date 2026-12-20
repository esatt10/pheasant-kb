from __future__ import annotations

import json
from typing import Any

from pheasant.extensions import extension_provenance_types

PUBLIC = {"allow": [], "public": True}

FILE_OWNED_NODE_TYPES = frozenset({"chunk", "heading", "symbol"})


def acl_subject(node_id: str, node_type: Any, artifact_id: Any) -> str:
    if artifact_id and (
        node_type in FILE_OWNED_NODE_TYPES or node_type in extension_provenance_types()
    ):
        return str(artifact_id)
    return str(node_id)


def normalize_acl(connector_type: str, raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if not raw:
        return None
    allow: list[str] = []
    public = False
    if connector_type in {"memory", "artifact"}:
        scope = str(raw.get("scope") or "")
        written_by = str(raw.get("written_by") or "")
        if scope == "org":
            public = True
        elif written_by:
            allow.append(written_by if ":" in written_by else f"user:{written_by}")
        else:
            return None
    elif connector_type in {"gdrive", "sharepoint"}:
        allow.extend(f"user:{str(owner).lower()}" for owner in raw.get("owners") or [])
        for grant in raw.get("permissions") or []:
            principal = sharing_principal(grant)
            if principal == "public":
                public = True
            elif principal:
                allow.append(principal)
    else:
        allow = [str(p) for p in raw.get("allow") or []]
        public = bool(raw.get("public", False))
    if not allow and not public:
        return None
    return {"allow": sorted(set(allow)), "public": public}


ORGANIZATION = "group:organization"


def sharing_principal(grant: dict[str, Any]) -> str | None:
    kind = str(grant.get("type") or "").lower()
    email = str(grant.get("emailAddress") or grant.get("email") or "").strip().lower()
    ident = str(grant.get("id") or "").strip()
    if kind == "anyone":
        return "public"
    if kind == "organization":
        return ORGANIZATION
    if kind == "domain":
        domain = str(grant.get("domain") or "").strip().lower()
        return f"domain:{domain}" if domain else None
    if kind in {"user", "group"}:
        name = email or ident.lower()
        return f"{kind}:{name}" if name else None
    if kind == "sitegroup":
        name = str(grant.get("name") or ident).strip()
        return f"group:sharepoint:{name.lower()}" if name else None
    return None


def domain_of(principal: str) -> str | None:
    bare = principal.split(":", 1)[-1]
    if "@" not in bare:
        return None
    domain = bare.rsplit("@", 1)[1].strip().lower()
    return f"domain:{domain}" if domain else None


def expand_principal(
    principal: str | None,
    groups: list[str] | None,
    config_groups: dict[str, list[str]] | None,
) -> set[str] | None:
    from pheasant.security.authorization import scoped_principal

    principal, groups = scoped_principal(principal, groups)
    if not principal:
        return None
    identities = {principal}
    identities.update(groups or [])
    bare = principal.split(":", 1)[-1]
    if ":" not in principal and "@" in principal:
        identities.add(f"user:{principal.lower()}")
    mapped = (config_groups or {}).get(principal) or (config_groups or {}).get(bare) or []
    for group in mapped:
        identities.add(group if group.startswith("group:") else f"group:{group}")
    if domain := domain_of(principal):
        identities.add(domain)
    if _of_home_tenant(principal):
        identities.add(ORGANIZATION)
    return identities


def _of_home_tenant(principal: str) -> bool:
    from pheasant.persistence import workspace_scope
    from pheasant.security.identity import current_identity

    home = workspace_scope.home_tenant()
    identity = current_identity()
    tenant = str(getattr(identity, "tenant_id", "") or "")
    if home is None or not getattr(identity, "is_person", False) or not tenant:
        return True
    if str(getattr(identity, "principal", "") or "").lower() != principal.lower():
        return True
    return tenant.lower() == home


def is_allowed(
    acl_json: str | None,
    identities: set[str] | None,
    *,
    default_public: bool,
) -> bool:
    if acl_json:
        try:
            acl = json.loads(acl_json)
        except (TypeError, ValueError):
            return False
    else:
        acl = PUBLIC if default_public else None
    if acl is None:
        return identities is not None and bool(identities)
    if acl.get("public"):
        return True
    if identities is None:
        return False
    return bool(identities.intersection(acl.get("allow") or []))


def withheld(acls: dict[str, Any], identities: Any, default_public: bool) -> int:
    return sum(
        1 for acl in acls.values() if not is_allowed(acl, identities, default_public=default_public)
    )
