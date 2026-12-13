"""Artifact ACL normalization + principal checks (Product Step 32.1/32.2).

Connectors capture raw source-ACL metadata in ``item.metadata["acl"]``
(reserved since Phase 31); this module normalizes each connector's shape
into one canonical, rule-based document stored on the artifact row::

    {"allow": ["user:<id>", "group:<id>", ...], "public": bool}

and answers the enforcement question at query time. Enforcement is
**opt-in** (``security.acl_enforced: false`` by default): with it off, or
with no principal supplied, behavior is byte-identical to pre-32. An
artifact with **no** ACL (filesystem/memory/git sources) follows the
region's ``security.default_visibility`` (``public`` by default —
a single-user region stays fully searchable).

The trust model: the region enforces *visibility*; the caller (the Synapse
router, or the region's own deployment perimeter) authenticates the
principal. Principals are strings (``user:...``/``group:...``); group
membership is expanded from ``security.groups`` config (an external IdP
sync loop is Step 32.4).
"""

from __future__ import annotations

import json
from typing import Any

from pheasant.extensions import extension_provenance_types

PUBLIC = {"allow": [], "public": True}

#: Graph node types minted once per file — the id embeds the file's path — so
#: the ``artifact_id`` they carry names their only owner, and that artifact's
#: ACL decides whether they may be shown. An ``entity`` or
#: ``external_reference`` is keyed by (source, name) and shared by every file
#: that mentions it: its ``artifact_id`` is whichever file wrote it last, which
#: says nothing about who may read the name, so those stay withheld. So does a
#: call-target ``symbol``, which carries no ``artifact_id`` at all.
FILE_OWNED_NODE_TYPES = frozenset({"chunk", "heading", "symbol"})


def acl_subject(node_id: str, node_type: Any, artifact_id: Any) -> str:
    """The artifact id whose ACL decides whether a node may be shown.

    The node itself when it *is* an artifact (or names no owner); the file
    that owns it when it is one of :data:`FILE_OWNED_NODE_TYPES`. A caller
    looks the result up with ``artifact_acls`` and withholds anything the
    lookup does not return, so a node resolving to neither is denied.
    """
    if artifact_id and (
        node_type in FILE_OWNED_NODE_TYPES or node_type in extension_provenance_types()
    ):
        return str(artifact_id)
    return str(node_id)


def normalize_acl(connector_type: str, raw: dict[str, Any] | None) -> dict[str, Any] | None:
    """Canonical ACL doc for one connector's captured metadata, or None.

    Deterministic rules per connector; None means "source expressed no
    ACL" and the region default applies.
    """
    if not raw:
        return None
    allow: list[str] = []
    public = False
    if connector_type in {"memory", "artifact"}:
        # Step 33.11 — an agent-memory record's ACL follows its *scope*, which
        # is the only thing the store knows about who a memory was for.
        #
        # `org` is a shared assertion and stays visible per the region default.
        # `user` and `session` were written by and for one principal, so they
        # are readable only by their writer — without this, `acl_enforced`
        # filtered every corpus document by principal while leaving one agent's
        # private notes readable by every other agent in the same region.
        scope = str(raw.get("scope") or "")
        written_by = str(raw.get("written_by") or "")
        if scope == "org":
            public = True
        elif written_by:
            allow.append(written_by if ":" in written_by else f"user:{written_by}")
        else:
            # No recorded writer and not org-scope: nothing can be asserted
            # about who may read it, so fall through to the region default
            # rather than inventing an owner.
            return None
    elif connector_type in {"gdrive", "sharepoint"}:
        # Team ready: answers follow the source's own sharing. Drive's
        # ``permissions`` and SharePoint's (shaped alike by the connector) name
        # people, groups, a whole domain, or anyone with the link.
        allow.extend(f"user:{str(owner).lower()}" for owner in raw.get("owners") or [])
        for grant in raw.get("permissions") or []:
            principal = sharing_principal(grant)
            if principal == "public":
                public = True
            elif principal:
                allow.append(principal)
    else:
        # Unknown connector: trust explicitly-shaped canonical docs only.
        allow = [str(p) for p in raw.get("allow") or []]
        public = bool(raw.get("public", False))
    if not allow and not public:
        return None
    return {"allow": sorted(set(allow)), "public": public}


#: Who an organization-wide sharing link reaches: every signed-in caller. A
#: region serves one organization's people (and the guests it granted), so a
#: link "anyone in the organization" may open is one any of them may cite.
ORGANIZATION = "group:organization"


def sharing_principal(grant: dict[str, Any]) -> str | None:
    """One sharing entry as a principal: ``user:``, ``group:``, ``domain:``,
    ``public`` for anyone with the link, or None when it names nobody."""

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
        # A SharePoint group: its members are SharePoint's, not the IdP's, so
        # it is kept by name and reported as unresolved until a group sync
        # carries it.
        name = str(grant.get("name") or ident).strip()
        return f"group:sharepoint:{name.lower()}" if name else None
    return None


def domain_of(principal: str) -> str | None:
    """``domain:example.com`` for ``user:pat@example.com``, else None."""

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
    """The principal's full identity set, or None for an anonymous caller."""
    from pheasant.security.authorization import scoped_principal

    principal, groups = scoped_principal(principal, groups)
    if not principal:
        return None
    identities = {principal}
    identities.update(groups or [])
    bare = principal.split(":", 1)[-1]
    if ":" not in principal and "@" in principal:
        # A signed-in person is their sign-in name; sharing names them user:<email>.
        identities.add(f"user:{principal.lower()}")
    mapped = (config_groups or {}).get(principal) or (config_groups or {}).get(bare) or []
    for group in mapped:
        identities.add(group if group.startswith("group:") else f"group:{group}")
    # A document shared with a whole domain, or by an organization-wide link,
    # is readable by these; nothing stored before sharing was read names them.
    if domain := domain_of(principal):
        identities.add(domain)
    identities.add(ORGANIZATION)
    return identities


def is_allowed(
    acl_json: str | None,
    identities: set[str] | None,
    *,
    default_public: bool,
) -> bool:
    """May a caller with ``identities`` (None = anonymous) see this artifact?"""
    if acl_json:
        try:
            acl = json.loads(acl_json)
        except (TypeError, ValueError):
            return False  # unreadable ACL fails closed
    else:
        acl = PUBLIC if default_public else None
    if acl is None:
        return identities is not None and bool(identities)  # private default:
        # any authenticated principal may see un-ACL'd artifacts; anonymous may not.
    if acl.get("public"):
        return True
    if identities is None:
        return False
    return bool(identities.intersection(acl.get("allow") or []))


def withheld(acls: dict[str, Any], identities: Any, default_public: bool) -> int:
    """How many of these candidate documents the caller may not read.

    Reported as a count beside the results (``withheld``), never their names:
    a reader learns that sharing kept something back, so they can ask its
    owner, without learning what it was.
    """

    return sum(
        1 for acl in acls.values() if not is_allowed(acl, identities, default_public=default_public)
    )
