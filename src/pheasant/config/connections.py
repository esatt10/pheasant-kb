from __future__ import annotations

from dataclasses import dataclass

from pheasant.config.model import ModelMixin


@dataclass
class ConnectionSettings(ModelMixin):
    enabled: bool = True
    key_env: str = "PHEASANT_CREDENTIAL_KEY"
    generate_key_file: bool = True
    public_url: str | None = None
    microsoft_tenant: str = "common"
    cache_seconds: int = 15
    oauth_timeout_seconds: int = 900
    envelope_version: int = 1

    def __post_init__(self) -> None:
        if not 0 <= int(self.cache_seconds) <= 3600:
            raise ValueError("security.connections.cache_seconds must be between 0 and 3600")
        if int(self.envelope_version) not in (1, 2):
            raise ValueError("security.connections.envelope_version is 1 or 2")
        if not 60 <= int(self.oauth_timeout_seconds) <= 86400:
            raise ValueError(
                "security.connections.oauth_timeout_seconds must be between 60 and 86400"
            )
