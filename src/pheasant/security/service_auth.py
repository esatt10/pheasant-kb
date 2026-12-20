from __future__ import annotations

import hmac
import os
import threading
from typing import Any

from pheasant.security.entra import EntraUnavailable, EntraVerifier, managed_identity_token

GRAPH_QUERY = "graph.query"
WORKER_PREPARE = "worker.prepare"
INGESTION_LAND = "ingestion.land"

_VERIFIERS: dict[tuple[str, tuple[str, ...]], EntraVerifier] = {}
_LOCK = threading.Lock()


def identity_enabled(identity: Any) -> bool:
    return bool(identity is not None and getattr(identity, "enabled", False))


def outbound_token(token_env: str, identity: Any = None) -> str:
    token = os.environ.get(str(token_env or ""), "")
    if token or not identity_enabled(identity):
        return token
    try:
        return managed_identity_token(
            str(identity.audience), str(getattr(identity, "managed_identity_client_id", "") or "")
        )
    except EntraUnavailable:
        return ""


def inbound_configured(token_env: str, identity: Any = None) -> bool:
    if os.environ.get(str(token_env or ""), ""):
        return True
    return identity_enabled(identity) and bool(_audiences(identity))


def _audiences(identity: Any) -> tuple[str, ...]:
    values = (getattr(identity, "app_id", ""), getattr(identity, "audience", ""))
    return tuple(sorted({str(v).strip() for v in values if str(v or "").strip()}))


def _verifier(identity: Any) -> EntraVerifier:
    key = (str(identity.tenant_id), _audiences(identity))
    with _LOCK:
        verifier = _VERIFIERS.get(key)
        if verifier is None:
            verifier = _VERIFIERS[key] = EntraVerifier(key[0], key[1])
        return verifier


def inbound_method(
    authorization: str | None, token_env: str, role: str, identity: Any = None
) -> str | None:
    scheme, _, supplied = str(authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not supplied:
        return None
    expected = os.environ.get(str(token_env or ""), "")
    if expected and hmac.compare_digest(
        supplied.encode("utf-8", "surrogateescape"), expected.encode("utf-8", "surrogateescape")
    ):
        return "service_token"
    if not identity_enabled(identity):
        return None
    claims = _verifier(identity).verify(supplied)
    if claims is None:
        return None
    roles = claims.get("roles") or []
    return "managed_identity" if isinstance(roles, list) and role in roles else None
