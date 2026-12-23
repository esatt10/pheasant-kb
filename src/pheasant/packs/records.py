from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.packs.container import canonical
from pheasant.packs.faults import KeyWithdrawn, Refused, Unverified
from pheasant.packs.keys import KeyPair, Signer, b64, fingerprint, unb64

LATEST = "latest.json"
VALID_DAYS = 7
MAX_RECORD_BYTES = 4 * 1024 * 1024
WITHDRAWN = (
    "The publisher withdrew the key this pack was signed with. Updates stop until an Admin "
    "checks the new key with the publisher and trusts it"
)
_LATEST = b"pheasant-pack-latest-v1\0"
_HANDOVER = b"pheasant-pack-handover-v1\0"


def _signed(pair: KeyPair, purpose: bytes, body: dict[str, Any]) -> dict[str, Any]:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    signature = Ed25519PrivateKey.from_private_bytes(pair.private).sign(purpose + canonical(body))
    return {"body": body, "publicKey": b64(pair.public), "signature": b64(signature)}


def _checked(purpose: bytes, held: Any, what: str) -> tuple[dict[str, Any], bytes]:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        public = unb64(held["publicKey"])
        Ed25519PublicKey.from_public_bytes(public).verify(
            unb64(held["signature"]), purpose + canonical(held["body"])
        )
        if not isinstance(held["body"], dict):
            raise ValueError("no body")
    except (InvalidSignature, KeyError, TypeError, ValueError):
        raise Unverified(what, "its signature does not belong to it") from None
    return held["body"], public


def latest(pair: KeyPair, body: dict[str, Any]) -> bytes:
    at = datetime.now(UTC)
    dated = {
        **body,
        "issued": at.isoformat(timespec="seconds"),
        "expires": (at + timedelta(days=VALID_DAYS)).isoformat(timespec="seconds"),
    }
    return canonical(_signed(pair, _LATEST, dated))


def handover(pair: KeyPair, new_public: bytes, replaces: str) -> dict[str, Any]:
    return _signed(
        pair,
        _HANDOVER,
        {"from": replaces, "to": b64(new_public), "at": datetime.now(UTC).isoformat()},
    )


def read_latest(data: bytes) -> tuple[dict[str, Any], Signer]:
    if len(data) > MAX_RECORD_BYTES:
        raise Refused("its latest record is too long")
    try:
        held = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Unverified(LATEST, "it is not readable JSON") from None
    body, public = _checked(_LATEST, held, LATEST)
    if not isinstance(body.get("version"), int) or not body.get("digest"):
        raise Refused("its latest record names no version")
    return body, Signer(fingerprint(public), b64(public), str(body.get("publisher") or "")[:200])


def expired(body: dict[str, Any]) -> bool:
    try:
        until = datetime.fromisoformat(str(body.get("expires")))
        return until < datetime.now(UTC)
    except (TypeError, ValueError):
        return True


def successor(
    known: str, signer: str, handovers: list[Any], withdrawn: list[str], recovery: str | None
) -> bool:
    if known in withdrawn and known == signer:
        raise KeyWithdrawn(WITHDRAWN)
    current, seen = known, set()
    while current != signer:
        seen.add(current)
        following = None
        for held in handovers:
            body, public = _checked(_HANDOVER, held, "the key handover")
            by = fingerprint(public)
            if body.get("from") != current or by not in {current, recovery}:
                continue
            if by == current and current in withdrawn:
                continue
            following = fingerprint(unb64(body["to"]))
            break
        if following is None or following in seen:
            return False
        current = following
    return True
