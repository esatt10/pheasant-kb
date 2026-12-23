from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pheasant.config.model import ModelMixin

SHARING_CHOICES = ("auto", "yes", "no")


@dataclass
class SourceSharingSettings(ModelMixin):
    pack: str = "auto"
    serve: str = "auto"

    def __post_init__(self) -> None:
        for name in ("pack", "serve"):
            value = str(getattr(self, name) or "auto").strip().lower()
            if value not in SHARING_CHOICES:
                raise ValueError(f"sharing.{name} is one of {', '.join(SHARING_CHOICES)}")
            setattr(self, name, value)


@dataclass
class PackSourceSettings(ModelMixin):
    digest: str = ""
    file: str = ""
    key: str = ""
    section: str | None = None
    origin: dict[str, Any] = field(default_factory=dict)
    terms: dict[str, Any] = field(default_factory=dict)
    attached: bool = False
