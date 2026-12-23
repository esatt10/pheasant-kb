from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pheasant.packs.container import digest_of
from pheasant.packs.faults import KeyUnavailable, Unverified

SIGNING = "signing"
OPENING = "opening"
ADDRESS_PREFIX = "pkaddr1"
_PROVIDER = "pack-key"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(str(text) + "=" * (-len(str(text)) % 4))


def fingerprint(public: bytes) -> str:
    text = hashlib.sha256(public).hexdigest()[:32]
    return "-".join(text[i : i + 4] for i in range(0, 32, 4))


@dataclass(frozen=True)
class KeyPair:
    kind: str
    public: bytes
    private: bytes

    @property
    def fingerprint(self) -> str:
        return fingerprint(self.public)


def generate(kind: str) -> KeyPair:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    made = Ed25519PrivateKey.generate() if kind == SIGNING else X25519PrivateKey.generate()
    return KeyPair(kind, made.public_key().public_bytes_raw(), made.private_bytes_raw())


def from_private(kind: str, private: bytes) -> KeyPair:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    made = Ed25519PrivateKey.from_private_bytes(private)
    return KeyPair(kind, made.public_key().public_bytes_raw(), private)


def seal_private(config: Any, pair: KeyPair) -> str:
    from pheasant.connections import vault

    try:
        key = vault.resolve_key(
            config.security.connections, config.pheasant.state_path, create=True
        )
        return vault.seal(key, pair.kind, _PROVIDER, {"private": b64(pair.private)})
    except vault.VaultUnavailable as exc:
        raise KeyUnavailable(f"This region cannot use its pack keys: {exc}") from exc


def region_key(config: Any, state: Any, kind: str) -> KeyPair:
    from pheasant.connections import vault

    try:
        key = vault.resolve_key(
            config.security.connections, config.pheasant.state_path, create=True
        )
        rows = state.rows("SELECT public_key, sealed FROM pack_keys WHERE kind=?", (kind,))
        if not rows:
            made = generate(kind)
            sealed = vault.seal(key, kind, _PROVIDER, {"private": b64(made.private)})
            state.execute(
                "INSERT INTO pack_keys(kind, public_key, sealed, created_at) VALUES(?,?,?,?) "
                "ON CONFLICT(kind) DO NOTHING",
                (kind, b64(made.public), sealed, datetime.now(UTC).isoformat(timespec="seconds")),
            )
            rows = state.rows("SELECT public_key, sealed FROM pack_keys WHERE kind=?", (kind,))
        held = vault.Connection(
            name=kind,
            provider=_PROVIDER,
            method="key",
            status="connected",
            sealed=rows[0]["sealed"],
        )
        secret = vault.unseal(key, held)
    except vault.VaultUnavailable as exc:
        raise KeyUnavailable(f"This region cannot use its pack keys: {exc}") from exc
    return KeyPair(kind, unb64(rows[0]["public_key"]), unb64(secret["private"]))


def address_of(public: bytes) -> str:
    return ADDRESS_PREFIX + b64(public)


def parse_recipient(text: str) -> tuple[str | None, bytes]:
    person, _, address = str(text or "").strip().rpartition("/")
    if not address.startswith(ADDRESS_PREFIX):
        raise ValueError(
            "a recipient is a workspace's pack address (pkaddr1...), or "
            "person@example.com/pkaddr1..."
        )
    try:
        public = unb64(address[len(ADDRESS_PREFIX) :])
    except ValueError:
        public = b""
    if len(public) != 32:
        raise ValueError(f"{address[:16]}... is not a complete pack address")
    return (person.strip().lower() or None), public


def sign(pair: KeyPair, manifest: bytes, publisher: str) -> bytes:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    digest = digest_of(manifest)
    signature = Ed25519PrivateKey.from_private_bytes(pair.private).sign(_message(digest))
    return json.dumps(
        {
            "algorithm": "ed25519",
            "digest": digest,
            "publicKey": b64(pair.public),
            "fingerprint": pair.fingerprint,
            "publisher": publisher,
            "signature": b64(signature),
        },
        sort_keys=True,
    ).encode("utf-8")


def _message(digest: str) -> bytes:
    return b"pheasant-knowledge-pack-v1\0" + digest.encode("ascii")


@dataclass(frozen=True)
class Signer:
    fingerprint: str
    public_key: str
    publisher: str


def verify(manifest: bytes, signature: bytes) -> Signer:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    where = "the signature"
    try:
        held = json.loads(signature.decode("utf-8"))
        public = unb64(held["publicKey"])
        if held.get("digest") != digest_of(manifest):
            raise Unverified("manifest.json", "it was changed after it was signed")
        Ed25519PublicKey.from_public_bytes(public).verify(
            unb64(held["signature"]), _message(held["digest"])
        )
    except (InvalidSignature, KeyError, TypeError, ValueError, UnicodeDecodeError):
        raise Unverified(where, "it does not belong to this manifest") from None
    return Signer(fingerprint(public), b64(public), str(held.get("publisher") or "")[:200])
