from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit

from pheasant.security.identity import (
    ENTRA_SSO,
    ENTRA_TOKEN,
    EXTENSION_OAUTH,
    LOCAL_SESSION,
    MCP_OAUTH,
    PERSONAL_KEY,
    Identity,
)

PROTOCOL_VERSION = 1
CLIENT_HEADER = "x-pheasant-extension"
PROTOCOL_HEADER = "x-pheasant-extension-protocol"
SCOPE = "pheasant"
PERSON_METHODS = frozenset(
    {EXTENSION_OAUTH, MCP_OAUTH, ENTRA_TOKEN, ENTRA_SSO, LOCAL_SESSION, PERSONAL_KEY}
)
CAPTURE_PREFIXES = ("/captures", "/trail", "/agent-searches", "/browser-jobs", "/me/browser-jobs")
RESERVED_HOST_SUFFIXES = (".chromiumapp.org", ".extensions.allizom.org")
CHROMIUM_ID = re.compile(r"^[a-p]{32}$")
GECKO_ID = re.compile(r"^[A-Za-z0-9._+-]{1,80}@[A-Za-z0-9.-]{1,80}$")
MOZ_ORIGIN = r"moz-extension://[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def configured(settings: Any) -> tuple[str, ...]:
    ids = [str(value).strip() for value in getattr(settings, "extension_clients", None) or ()]
    return tuple(value for value in ids if CHROMIUM_ID.match(value) or GECKO_ID.match(value))


def redirect_uri(extension_id: str) -> str:
    if CHROMIUM_ID.match(extension_id):
        return f"https://{extension_id}.chromiumapp.org/"
    digest = hashlib.sha1(extension_id.encode("utf-8")).hexdigest()  # noqa: S324
    return f"https://{digest}.extensions.allizom.org/"


def is_extension_client(settings: Any, client_id: str) -> bool:
    return bool(client_id) and client_id in configured(settings)


def client_metadata(settings: Any, client_id: str) -> dict[str, Any] | None:
    if not is_extension_client(settings, client_id):
        return None
    return {
        "client_id": client_id,
        "client_name": "pheasant browser extension",
        "redirect_uris": [redirect_uri(client_id)],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "scope": SCOPE,
    }


def claims_reserved_host(uris: Iterable[Any]) -> bool:
    for uri in uris:
        host = (urlsplit(str(uri)).hostname or "").lower()
        if any(host.endswith(suffix) or host == suffix[1:] for suffix in RESERVED_HOST_SUFFIXES):
            return True
    return False


def origin_regex(settings: Any) -> str | None:
    ids = configured(settings)
    parts = [f"chrome-extension://{value}" for value in ids if CHROMIUM_ID.match(value)]
    if any(not CHROMIUM_ID.match(value) for value in ids):
        parts.append(MOZ_ORIGIN)
    return f"^({'|'.join(parts)})$" if parts else None


def is_capture_path(path: str) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for prefix in CAPTURE_PREFIXES)


def presented_client(headers: Mapping[str, str]) -> str:
    named = str(headers.get(CLIENT_HEADER) or "").strip()
    if named:
        return named
    origin = str(headers.get("origin") or "")
    if origin.startswith("chrome-extension://"):
        return origin.removeprefix("chrome-extension://").strip("/")
    return ""


def refusal(identity: Identity, path: str, headers: Mapping[str, str]) -> str | None:
    if identity.method == EXTENSION_OAUTH:
        presented = presented_client(headers)
        if presented and presented != identity.client_id:
            return "this sign-in belongs to a different browser extension"
        version = str(headers.get(PROTOCOL_HEADER) or "").strip()
        if version and version != str(PROTOCOL_VERSION):
            return f"this region speaks extension protocol {PROTOCOL_VERSION}; update the extension"
    if is_capture_path(path) and (not identity.is_person or identity.method not in PERSON_METHODS):
        return "captures and the trail need a signed-in person"
    return None
