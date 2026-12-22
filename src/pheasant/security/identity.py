from __future__ import annotations

import contextvars
from dataclasses import dataclass, field

API_TOKEN = "api_token"
ENTRA_TOKEN = "entra_token"
ENTRA_SSO = "entra_sso"
PERSONAL_KEY = "personal_key"
MCP_OAUTH = "mcp_oauth"
SERVICE_TOKEN = "service_token"
MANAGED_IDENTITY = "managed_identity"
WORKPLACE_LINK = "workplace_link"
LOCAL_SESSION = "local_session"
EXTENSION_OAUTH = "extension_oauth"

SHARED_TOKEN_PRINCIPAL = "shared-token"


@dataclass(frozen=True)
class Identity:
    principal: str
    method: str
    display_name: str = ""
    subject: str = ""
    roles: tuple[str, ...] = field(default_factory=tuple)
    token_id: str = ""
    tenant_id: str = ""
    permissions: tuple[str, ...] | None = None
    expires_at: float | None = None
    client_name: str = ""
    client_id: str = ""

    @property
    def is_person(self) -> bool:
        return self.method in {
            ENTRA_TOKEN,
            ENTRA_SSO,
            PERSONAL_KEY,
            MCP_OAUTH,
            EXTENSION_OAUTH,
            WORKPLACE_LINK,
            LOCAL_SESSION,
        }

    def as_dict(self) -> dict[str, object]:
        from pheasant.security.authorization import permissions

        return {
            "principal": self.principal,
            "auth_method": self.method,
            "display_name": self.display_name or self.principal,
            "roles": list(self.roles),
            "person": self.is_person,
            "subject": self.subject,
            "tenant_id": self.tenant_id,
            "permissions": sorted(permissions(self)),
            "role": next((r for r in ("Admin", "Contributor", "Reader") if r in self.roles), None),
        }


_CURRENT: contextvars.ContextVar[Identity | None] = contextvars.ContextVar(
    "pheasant_identity", default=None
)


def current_identity() -> Identity | None:
    return _CURRENT.get()


def bind_identity(identity: Identity | None) -> contextvars.Token:
    return _CURRENT.set(identity)


def reset_identity(token: contextvars.Token) -> None:
    _CURRENT.reset(token)


def effective_principal(asserted: str | None) -> str | None:
    identity = _CURRENT.get()
    if identity is not None and identity.principal and identity.is_person:
        return identity.principal
    return asserted or (identity.principal if identity is not None else None) or None
