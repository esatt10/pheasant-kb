from __future__ import annotations

from dataclasses import dataclass, field

from pheasant.config.model import ModelMixin

MODES = ("open", "listed")


@dataclass
class OutboundSettings(ModelMixin):
    mode: str = "open"
    allow: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"security.outbound.mode must be one of {', '.join(MODES)}")
        self.allow = [str(host).strip().lower() for host in self.allow if str(host).strip()]
