from __future__ import annotations

from dataclasses import dataclass, field

from pheasant.config.model import ModelMixin


@dataclass
class MemorySynthesisSettings(ModelMixin):
    enabled: bool = False
    provider: str = "auto"
    model: str | None = None
    base_url: str | None = None
    api_key_env: str | None = None
    max_output_tokens: int = 1024
    request_timeout_seconds: float = 60.0
    max_calls_per_pass: int = 20
    max_input_chars: int = 6000
    min_cluster_size: int = 3
    max_jaccard: float = 0.55


@dataclass
class MemoryFormationSettings(ModelMixin):
    enabled: bool = False
    session_digest: bool = True
    auto_admit: bool = False
    min_observations: int = 3
    min_sessions: int = 2
    max_candidates_per_pass: int = 50
    candidate_ttl_days: int = 30
    rules: list[str] = field(
        default_factory=lambda: [
            "session-digest-v1",
            "alias-cooccurrence-v1",
            "path-affinity-v1",
            "retrieval-gap-v1",
        ]
    )


@dataclass
class KnowledgeGapSettings(ModelMixin):
    enabled: bool = False
    window_days: int = 14
    similarity: float = 0.5
    max_rows_per_pass: int = 2000
    max_causes_per_pass: int = 50
    recheck_cap: int = 50
    close_coverage: float = 0.6
    scan_interval_seconds: int = 300


@dataclass
class MemorySettings(ModelMixin):
    consolidation_enabled: bool = True
    session_ttl_days: int | None = None
    user_ttl_days: int | None = None
    org_ttl_days: int | None = None
    supersede_retention_days: int = 0

    default_policy: str = "auto"
    steering_enabled: bool = False
    usage_tracking: bool = False
    max_records: int | None = None

    session_max_records: int | None = None
    user_max_records: int | None = None
    org_max_records: int | None = None
    max_records_per_subject: int | None = None

    about_max_targets: int = 3

    reinforcement_enabled: bool = True

    compaction_enabled: bool = False
    compaction_similarity_threshold: float = 0.6
    compaction_min_cluster_size: int = 2

    synthesis: MemorySynthesisSettings = field(default_factory=MemorySynthesisSettings)

    formation: MemoryFormationSettings = field(default_factory=MemoryFormationSettings)

    gaps: KnowledgeGapSettings = field(default_factory=KnowledgeGapSettings)
