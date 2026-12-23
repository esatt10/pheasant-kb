from __future__ import annotations

import json
from typing import Any

from pheasant.packs import keys, records
from pheasant.packs.faults import PackFault
from pheasant.security.authorization import PermissionDenied, require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, audit
from pheasant.services.errors import InvalidRequest
from pheasant.services.pack_errors import from_fault
from pheasant.services.packs import now

RECOVERY = "recovery"


def _require_admin() -> None:
    require_permission("security.manage")
    identity = current_identity()
    if identity is not None and not identity.is_person:
        raise PermissionDenied("security.manage")


def _recovery(context: ServiceContext) -> bytes | None:
    rows = context.state.rows("SELECT public_key FROM pack_keys WHERE kind=?", (RECOVERY,))
    return keys.unb64(rows[0]["public_key"]) if rows else None


def make_recovery(context: ServiceContext) -> dict[str, Any]:
    _require_admin()
    if _recovery(context) is not None:
        raise InvalidRequest(
            "a recovery key was made already, and it is shown once. Packs name it, so it is kept"
        )
    made = keys.generate(keys.SIGNING)
    context.state.execute(
        "INSERT INTO pack_keys(kind, public_key, sealed, created_at) VALUES(?,?,'',?) "
        "ON CONFLICT(kind) DO NOTHING",
        (RECOVERY, keys.b64(made.public), now()),
    )
    if _recovery(context) != made.public:
        raise InvalidRequest("a recovery key was made just now by someone else")
    audit.record(context.state, "pack.recovery_key_made", "pack_key", made.fingerprint)
    return {
        "fingerprint": made.fingerprint,
        "recovery_key": keys.b64(made.private),
        "next": {
            "action": "keep this offline: it is not stored here and is not shown again. "
            "It lets subscribers move to a new key if this region's is lost or stolen",
            "who": "you",
        },
    }


def _offline(context: ServiceContext, private: str) -> keys.KeyPair:
    try:
        pair = keys.from_private(keys.SIGNING, keys.unb64(private.strip()))
    except ValueError:
        raise InvalidRequest("that is not a recovery key") from None
    if pair.public != _recovery(context):
        raise InvalidRequest("that is not this region's recovery key")
    return pair


def rotate(
    context: ServiceContext, withdraw: bool = False, recovery_key: str | None = None
) -> dict[str, Any]:
    from pheasant.services import pack_publish

    _require_admin()
    offline = _offline(context, recovery_key) if recovery_key else None
    try:
        old = keys.region_key(context.config, context.state, keys.SIGNING)
        new = keys.generate(keys.SIGNING)
        signer = offline if withdraw else old
        statement = (
            json.dumps(records.handover(signer, new.public, old.fingerprint)) if signer else None
        )
        sealed = keys.seal_private(context.config, new)
    except PackFault as fault:
        raise from_fault(fault) from fault
    with context.state.conn:
        context.state.conn.execute(
            "INSERT INTO pack_handovers(from_fingerprint, statement, withdrawn, created_at) "
            "VALUES(?,?,?,?)",
            (old.fingerprint, statement, int(withdraw), now()),
        )
        context.state.conn.execute(
            "UPDATE pack_keys SET public_key=?, sealed=?, created_at=? WHERE kind=?",
            (keys.b64(new.public), sealed, now(), keys.SIGNING),
        )
    audit.record(
        context.state,
        "pack.signing_key_changed",
        "pack_key",
        new.fingerprint,
        details={"replaces": old.fingerprint, "withdrawn": withdraw},
    )
    for row in context.state.rows("SELECT series FROM pack_series"):
        pack_publish.write_channel(context, str(row["series"]))
    return {
        "fingerprint": new.fingerprint,
        "replaces": old.fingerprint,
        "withdrawn": withdraw,
        "subscribers": "they follow by themselves"
        if statement
        else "each one stops until an Admin there checks and trusts the new fingerprint",
    }
