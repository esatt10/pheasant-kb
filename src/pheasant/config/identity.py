from __future__ import annotations

from dataclasses import dataclass, field

from pheasant.config.model import ModelMixin

PINNED_CHROMIUM_EXTENSION_ID = "ijgnafdhacinpdhinfnbennhfikcpdbm"
PINNED_FIREFOX_EXTENSION_ID = "capture@pheasant-kb.extension"


@dataclass
class EntraSettings(ModelMixin):
    enabled: bool = False
    tenant_id: str = ""
    client_id: str = ""
    audiences: list[str] = field(default_factory=list)
    allowed_roles: list[str] = field(default_factory=lambda: ["Reader", "Contributor", "Admin"])
    role_assignments: dict[str, str] | None = None
    delegated_access: bool = False
    public_url: str = ""
    federated_identity_client_id: str = ""
    client_secret_env: str = "PHEASANT_ENTRA_CLIENT_SECRET"
    session_hours: int = 8
    session_idle_minutes: int = 60
    personal_key_max_days: int = 365
    oauth_access_minutes: int = 60
    oauth_refresh_days: int = 30
    account_check_minutes: int = 0
    extension_clients: list[str] = field(
        default_factory=lambda: [PINNED_CHROMIUM_EXTENSION_ID, PINNED_FIREFOX_EXTENSION_ID]
    )

    def __post_init__(self) -> None:
        if self.session_hours < 1:
            raise ValueError("security.entra.session_hours must be at least 1")
        if self.session_idle_minutes and self.session_idle_minutes < 10:
            raise ValueError("security.entra.session_idle_minutes must be 0 or at least 10")
        if self.account_check_minutes < 0:
            raise ValueError("security.entra.account_check_minutes cannot be negative")


@dataclass
class IdPSettings(ModelMixin):
    enabled: bool = False
    provider: str = "scim"
    base_url: str = ""
    api_key_env: str = "IDP_TOKEN"
    sync_interval_minutes: int = 60
    staleness_max_minutes: int = 1440
    disable_inactive_users: bool = True


@dataclass
class ServiceIdentitySettings(ModelMixin):
    enabled: bool = False
    tenant_id: str = ""
    audience: str = ""
    app_id: str = ""
    managed_identity_client_id: str = ""


@dataclass
class ApiAuthSettings(ModelMixin):
    token_env: str = "PHEASANT_API_TOKEN"
    role_tokens: dict[str, str] = field(default_factory=dict)
    behind_authenticating_proxy: bool = False
    public_paths: list[str] = field(default_factory=lambda: ["/health", "/ready", "/metrics"])
