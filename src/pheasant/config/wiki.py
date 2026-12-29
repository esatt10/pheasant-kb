from __future__ import annotations

from dataclasses import dataclass

from pheasant.config.model import ModelMixin

PUBLISH, ASK = "publish", "ask"


@dataclass
class WikiSettings(ModelMixin):
    enabled: bool = False
    publishing: str = PUBLISH
    first_build_limit: float = 1.0
    monthly_limit: float = 10.0
    min_documents: int = 3
    max_pages: int = 200
    new_pages_per_sync: int = 10
    interval_seconds: float = 15.0

    def __post_init__(self) -> None:
        if self.publishing not in (PUBLISH, ASK):
            raise ValueError(f"wiki.publishing must be {PUBLISH} or {ASK}")
        for name in ("first_build_limit", "monthly_limit"):
            if getattr(self, name) < 0:
                raise ValueError(f"wiki.{name} cannot be negative")
        for name in ("min_documents", "max_pages", "new_pages_per_sync", "interval_seconds"):
            if getattr(self, name) <= 0:
                raise ValueError(f"wiki.{name} must be more than 0")
