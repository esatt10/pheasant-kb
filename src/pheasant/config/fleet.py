from __future__ import annotations

from dataclasses import dataclass

from pheasant.config.model import ModelMixin


@dataclass
class FleetSettings(ModelMixin):
    enabled: bool = False
    slot: str = ""
    url: str = ""
    dsn_env: str = "PHEASANT_FLEET_DATABASE_URL"
    claimed: bool = False
