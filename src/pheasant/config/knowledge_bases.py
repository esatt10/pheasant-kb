from __future__ import annotations

from dataclasses import dataclass

from pheasant.config.model import ModelMixin


@dataclass
class KnowledgeBaseSettings(ModelMixin):
    enabled: bool = True
    default_ttl_days: int = 0
    purge_grace_hours: int = 336
    private_retention_days: int = 30
    max_pooled: int = 200
    pooled_limit_gb: float = 0.0
