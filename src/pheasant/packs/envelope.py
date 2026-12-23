from __future__ import annotations

import hashlib
import json
import os
import struct
from typing import Any, BinaryIO

from pheasant.packs.faults import Private, Refused, Unverified
from pheasant.packs.keys import KeyPair, b64, fingerprint, unb64

MAGIC = b"PKPACKE1"
FRAME = 1024 * 1024
TAG = 16
MAX_HEADER = 256 * 1024
MAX_RECIPIENTS = 200


def _wrapping_key(shared: bytes, ephemeral: bytes, public: bytes) -> bytes:
    from cryptography.hazmat.primitives.hashes import SHA256
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    return HKDF(
        algorithm=SHA256(), length=32, salt=ephemeral + public, info=b"pheasant-pack-recipient-v1"
    ).derive(shared)


def _person(salt: str, person: str) -> str:
    return hashlib.sha256(f"{salt}\0{person.strip().lower()}".encode()).hexdigest()


def _nonce(counter: int) -> bytes:
    return struct.pack(">IQ", 0, counter)


class SealedWriter:
    def __init__(self, target: BinaryIO, recipients: list[tuple[str | None, bytes]]) -> None:
        from cryptography.hazmat.primitives.asymmetric.x25519 import (
            X25519PrivateKey,
            X25519PublicKey,
        )
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        if not recipients or len(recipients) > MAX_RECIPIENTS:
            raise ValueError(f"a pack is encrypted to 1 to {MAX_RECIPIENTS} recipients")
        content_key = os.urandom(32)
        salt = b64(os.urandom(16))
        wrapped = []
        for person, public in recipients:
            ephemeral = X25519PrivateKey.generate()
            ephemeral_public = ephemeral.public_key().public_bytes_raw()
            shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(public))
            bound = _person(salt, person) if person else None
            nonce = os.urandom(12)
            sealed = AESGCM(_wrapping_key(shared, ephemeral_public, public)).encrypt(
                nonce, content_key, (bound or "").encode("ascii")
            )
            wrapped.append(
                {
                    "key": fingerprint(public),
                    "ephemeral": b64(ephemeral_public),
                    "wrapped": b64(nonce + sealed),
                    **({"person": bound} if bound else {}),
                }
            )
        header = json.dumps({"salt": salt, "recipients": wrapped}, sort_keys=True).encode("utf-8")
        self._target = target
        self._cipher = AESGCM(content_key)
        self._aad = hashlib.sha256(header).digest()
        self._pending = bytearray()
        self._counter = 0
        target.write(MAGIC + struct.pack(">I", len(header)) + header)

    def write(self, data: bytes) -> int:
        self._pending += data
        while len(self._pending) > FRAME:
            self._frame(bytes(self._pending[:FRAME]), last=False)
            del self._pending[:FRAME]
        return len(data)

    def _frame(self, plain: bytes, *, last: bool) -> None:
        sealed = self._cipher.encrypt(
            _nonce(self._counter), plain, self._aad + (b"\1" if last else b"\0")
        )
        self._target.write(struct.pack(">I?", len(sealed), last) + sealed)
        self._counter += 1

    def close(self) -> None:
        self._frame(bytes(self._pending), last=True)
        self._pending.clear()


class SealedReader:
    def __init__(self, source: BinaryIO, pair: KeyPair, person: str | None) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        header = _header(source)
        self._source = source
        self._cipher = AESGCM(_content_key(header, pair, person))
        self._aad = hashlib.sha256(header).digest()
        self._buffer = b""
        self._counter = 0
        self._done = False

    def _next(self) -> bytes:
        from cryptography.exceptions import InvalidTag

        head = self._source.read(5)
        if len(head) != 5:
            raise Unverified("the encrypted envelope", "it was cut short")
        size, last = struct.unpack(">I?", head)
        if not TAG <= size <= FRAME + TAG:
            raise Refused("its encrypted envelope is malformed")
        sealed = self._source.read(size)
        try:
            plain = self._cipher.decrypt(
                _nonce(self._counter), sealed, self._aad + (b"\1" if last else b"\0")
            )
        except InvalidTag:
            raise Unverified("the encrypted envelope", "it was changed or cut short") from None
        self._counter += 1
        self._done = last
        return plain

    def read(self, size: int = -1) -> bytes:
        parts, held = [self._buffer], len(self._buffer)
        while not self._done and (size < 0 or held < size):
            block = self._next()
            parts.append(block)
            held += len(block)
        joined = b"".join(parts)
        if size < 0:
            self._buffer = b""
            return joined
        self._buffer = joined[size:]
        return joined[:size]


def is_sealed(source: BinaryIO) -> bool:
    found = source.read(len(MAGIC)) == MAGIC
    source.seek(0)
    return found


def _header(source: BinaryIO) -> bytes:
    if source.read(len(MAGIC)) != MAGIC:
        raise Refused("it is not an encrypted pack")
    raw = source.read(4)
    size = struct.unpack(">I", raw)[0] if len(raw) == 4 else 0
    if not 0 < size <= MAX_HEADER:
        raise Refused("its encrypted envelope is malformed")
    header = source.read(size)
    if len(header) != size:
        raise Unverified("the encrypted envelope", "it was cut short")
    return header


def _content_key(header: bytes, pair: KeyPair, person: str | None) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        held: dict[str, Any] = json.loads(header.decode("utf-8"))
        entries = [e for e in held["recipients"] if e["key"] == pair.fingerprint]
        salt = str(held["salt"])
    except (KeyError, TypeError, ValueError, UnicodeDecodeError):
        raise Refused("its encrypted envelope is malformed") from None
    if not entries:
        raise Private(
            "This pack is encrypted to someone else. Ask its publisher to encrypt it to this "
            "workspace's pack address"
        )
    mine = _person(salt, person) if person else None
    allowed = [e for e in entries if not e.get("person") or e.get("person") == mine]
    if not allowed:
        raise Private("This pack is encrypted to a named person here, and that is not you")
    for entry in allowed:
        try:
            ephemeral = unb64(entry["ephemeral"])
            shared = X25519PrivateKey.from_private_bytes(pair.private).exchange(
                X25519PublicKey.from_public_bytes(ephemeral)
            )
            blob = unb64(entry["wrapped"])
            return AESGCM(_wrapping_key(shared, ephemeral, pair.public)).decrypt(
                blob[:12], blob[12:], str(entry.get("person") or "").encode("ascii")
            )
        except (InvalidTag, KeyError, TypeError, ValueError):
            continue
    raise Unverified("the encrypted envelope", "its key does not open")
