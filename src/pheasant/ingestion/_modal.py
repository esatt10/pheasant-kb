from __future__ import annotations

import hashlib


def sidecar_text(sidecar: bytes | None) -> str | None:
    if sidecar is None:
        return None
    text = sidecar.decode("utf-8", errors="ignore").strip()
    return text or None


def stub_fingerprint(content: bytes) -> str:
    return hashlib.blake2b(content, digest_size=6).hexdigest()
