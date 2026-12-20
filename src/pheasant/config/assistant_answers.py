from __future__ import annotations

from dataclasses import dataclass

from pheasant.config.model import ModelMixin

CONFLICT_MODES = ("off", "on")
REUSE_MODES = ("off", "auto")


@dataclass
class AssistantConflictSettings(ModelMixin):
    mode: str = "off"
    max_pairs: int = 6
    threshold: float = 0.6
    passage_chars: int = 1200
    max_output_tokens: int = 1200

    def __post_init__(self) -> None:
        if self.mode not in CONFLICT_MODES:
            raise ValueError(f"assistant.conflicts.mode must be one of {', '.join(CONFLICT_MODES)}")
        if not 1 <= int(self.max_pairs) <= 15:
            raise ValueError("assistant.conflicts.max_pairs must be between 1 and 15")
        if not 0.0 <= float(self.threshold) <= 1.0:
            raise ValueError("assistant.conflicts.threshold must be between 0 and 1")
        if not 200 <= int(self.passage_chars) <= 8000:
            raise ValueError("assistant.conflicts.passage_chars must be between 200 and 8000")


@dataclass
class AssistantReuseSettings(ModelMixin):
    mode: str = "off"
    ttl_seconds: int = 86400

    def __post_init__(self) -> None:
        if self.mode not in REUSE_MODES:
            raise ValueError(f"assistant.reuse.mode must be one of {', '.join(REUSE_MODES)}")
        if not 60 <= int(self.ttl_seconds) <= 30 * 86400:
            raise ValueError("assistant.reuse.ttl_seconds must be between 60 and 2592000")
