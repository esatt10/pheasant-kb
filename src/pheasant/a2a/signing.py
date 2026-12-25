from __future__ import annotations

import base64
import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

_OPTIONAL = frozenset(
    {"streaming", "pushNotifications", "extendedAgentCard", "documentationUrl", "iconUrl"}
)
_REQUIRED = frozenset(
    {
        "name",
        "description",
        "supportedInterfaces",
        "version",
        "capabilities",
        "defaultInputModes",
        "defaultOutputModes",
        "skills",
        "id",
        "tags",
        "url",
        "protocolBinding",
        "protocolVersion",
        "scheme",
    }
)


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _present(value: Any, *, keep_empty: bool = False) -> Any:
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            shown = _present(item, keep_empty=key in ("schemes", "securitySchemes"))
            blank = shown in ("", 0, False, None) or shown in ([], {})
            if blank and not (keep_empty or key in _REQUIRED or key in _OPTIONAL):
                continue
            if shown is None:
                continue
            out[key] = shown
        return out
    if isinstance(value, list):
        return [_present(item) for item in value]
    return value


def _sorted(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _sorted(value[key]) for key in sorted(value, key=lambda k: k.encode("utf-16-be"))
        }
    if isinstance(value, list):
        return [_sorted(item) for item in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def canonical(card: dict[str, Any]) -> bytes:
    body = _present({key: value for key, value in card.items() if key != "signatures"})
    return json.dumps(_sorted(body), ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def key_text(env_name: str) -> str:
    value = os.environ.get(env_name, "").strip()
    if value:
        return value.replace("\\n", "\n")
    path = os.environ.get(f"{env_name}_FILE", "").strip()
    return Path(path).read_text(encoding="utf-8").strip() if path else ""


@lru_cache(maxsize=4)
def _private(text: str) -> Any:
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    key = load_pem_private_key(text.encode("utf-8"), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        raise ValueError("the A2A signing key is a P-256 private key in PEM")
    return key


def public_jwk(text: str) -> dict[str, str]:
    numbers = _private(text).public_key().public_numbers()
    core = {
        "crv": "P-256",
        "kty": "EC",
        "x": b64(numbers.x.to_bytes(32, "big")),
        "y": b64(numbers.y.to_bytes(32, "big")),
    }
    digest = hashlib.sha256(json.dumps(core, separators=(",", ":")).encode()).digest()
    return {**core, "alg": "ES256", "use": "sig", "kid": b64(digest)}


def sign(card: dict[str, Any], text: str, jku: str | None = None) -> dict[str, str]:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    header: dict[str, str] = {"alg": "ES256", "typ": "JOSE", "kid": public_jwk(text)["kid"]}
    if jku:
        header["jku"] = jku
    protected = b64(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    signed = f"{protected}.{b64(canonical(card))}".encode("ascii")
    r, s = decode_dss_signature(_private(text).sign(signed, ec.ECDSA(hashes.SHA256())))
    return {
        "protected": protected,
        "signature": b64(r.to_bytes(32, "big") + s.to_bytes(32, "big")),
    }


def header_of(signature: dict[str, Any]) -> dict[str, Any]:
    try:
        found = json.loads(unb64(str(signature.get("protected") or "")))
    except (ValueError, UnicodeDecodeError):
        return {}
    return found if isinstance(found, dict) else {}


def verify(card: dict[str, Any], signature: dict[str, Any], jwk: dict[str, Any]) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

    if header_of(signature).get("alg") != "ES256" or jwk.get("crv") != "P-256":
        return False
    try:
        public = ec.EllipticCurvePublicNumbers(
            int.from_bytes(unb64(str(jwk["x"])), "big"),
            int.from_bytes(unb64(str(jwk["y"])), "big"),
            ec.SECP256R1(),
        ).public_key()
        raw = unb64(str(signature["signature"]))
        if len(raw) != 64:
            return False
        signed = f"{signature['protected']}.{b64(canonical(card))}".encode("ascii")
        public.verify(
            encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
            signed,
            ec.ECDSA(hashes.SHA256()),
        )
    except (InvalidSignature, KeyError, ValueError):
        return False
    return True
