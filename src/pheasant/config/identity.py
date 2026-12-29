from __future__ import annotations

from dataclasses import dataclass, field

from pheasant.config.model import ModelMixin

PINNED_CHROMIUM_EXTENSION_ID = "ijgnafdhacinpdhinfnbennhfikcpdbm"
PINNED_FIREFOX_EXTENSION_ID = "capture@pheasant-kb.extension"

PERSONAL_MICROSOFT_TENANT = "9188040d-6c67-4c5b-b112-36a304b66dad"


@dataclass
class SignInProvider(ModelMixin):
    tenant_id: str = ""
    client_id: str = ""
    client_secret_env: str = ""
    label: str = ""
    role_assignments: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.tenant_id = str(self.tenant_id or "").strip()
        if self.tenant_id.lower() == "consumers":
            self.tenant_id = PERSONAL_MICROSOFT_TENANT
        if not (self.tenant_id and self.client_id and self.client_secret_env):
            raise ValueError(
                "security.entra.other_providers needs tenant_id, client_id and client_secret_env"
            )


@dataclass
class EntraSettings(ModelMixin):
    enabled: bool = False
    tenant_id: str = ""
    client_id: str = ""
    audiences: list[str] = field(default_factory=list)
    allowed_roles: list[str] = field(default_factory=lambda: ["Reader", "Contributor", "Admin"])
    role_assignments: dict[str, str] | None = None
    delegated_access: bool = False
    other_providers: list[SignInProvider] = field(default_factory=list)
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
        tenants = [
            str(self.tenant_id).lower(),
            *(p.tenant_id.lower() for p in self.other_providers),
        ]
        if self.other_providers and not self.delegated_access:
            raise ValueError(
                "security.entra.other_providers needs delegated_access: true, so that only "
                "people granted access can sign in"
            )
        if self.other_providers and len(set(tenants)) < len(tenants):
            raise ValueError("security.entra.other_providers names one provider twice")

    def home_tenants(self) -> tuple[str, ...]:
        return (self.tenant_id, *(one.tenant_id for one in self.other_providers))

    def other_provider(self, tenant_id: str) -> SignInProvider | None:
        return next((one for one in self.other_providers if one.tenant_id == tenant_id), None)

    def pinned(self) -> dict[tuple[str, str], str]:
        found = {(self.tenant_id, who): role for who, role in (self.role_assignments or {}).items()}
        for one in self.other_providers:
            found.update({(one.tenant_id, who): role for who, role in one.role_assignments.items()})
        return found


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
