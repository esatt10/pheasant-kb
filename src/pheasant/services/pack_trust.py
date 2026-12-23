from __future__ import annotations

from typing import Any

from pheasant.packs import keys
from pheasant.persistence import pack_tables
from pheasant.security.authorization import PermissionDenied, require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, audit, pack_approvals, pack_open
from pheasant.services.errors import InvalidRequest
from pheasant.services.packs import now


def signers(context: ServiceContext) -> dict[str, Any]:
    workspace = pack_open._workspace(context)
    return {
        "signers": [
            {key: row[key] for key in ("fingerprint", "publisher", "trusted_by", "trusted_at")}
            for row in context.state.rows(
                "SELECT * FROM pack_signers WHERE workspace_id=? ORDER BY trusted_at", (workspace,)
            )
        ]
    }


def trust_signer(context: ServiceContext, pack: str, fingerprint: str) -> dict[str, Any]:
    require_permission("security.manage")
    identity = current_identity()
    if identity is not None and not identity.is_person:
        raise PermissionDenied("security.manage")
    offered = _offered(context, pack)
    head = None if offered else pack_open._find(context, pack)
    signer = offered or head.signer  # type: ignore[union-attr]
    if fingerprint.strip() != signer.fingerprint:
        raise InvalidRequest("that fingerprint is not the one this pack is signed with")
    workspace = pack_open._workspace(context)
    context.state.execute(
        "INSERT INTO pack_signers(workspace_id, fingerprint, public_key, publisher, trusted_by, "
        "trusted_at) VALUES(?,?,?,?,?,?) ON CONFLICT(workspace_id, fingerprint) DO NOTHING",
        (
            workspace,
            signer.fingerprint,
            signer.public_key,
            signer.publisher,
            pack_approvals.me(),
            now(),
        ),
    )
    audit.record(
        context.state,
        "pack.signer_trusted",
        "pack_signer",
        signer.fingerprint,
        details={"publisher": signer.publisher},
    )
    return pack_open._describe(context, head) if head else signers(context)


def _offered(context: ServiceContext, name: str) -> keys.Signer | None:
    row = pack_tables.followed(context.state).get(name)
    held = (row or {}).get("detail", {}).get("offered_signer")
    if not held or context.knowledge_base(name) != name:
        return None
    return keys.Signer(**held)


def forget_signer(context: ServiceContext, fingerprint: str) -> dict[str, Any]:
    require_permission("security.manage")
    context.state.execute(
        "DELETE FROM pack_signers WHERE workspace_id=? AND fingerprint=?",
        (pack_open._workspace(context), fingerprint),
    )
    audit.record(context.state, "pack.signer_removed", "pack_signer", fingerprint)
    return signers(context)
