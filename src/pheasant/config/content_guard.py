from __future__ import annotations

from dataclasses import dataclass, field

from pheasant.config.model import ModelMixin


@dataclass
class ContentGuardSettings(ModelMixin):
    enabled: bool = False
    actions: dict[str, str] = field(default_factory=dict)
    custom_patterns: list[str] = field(default_factory=list)
    business_contact_exception: bool = True

    def __post_init__(self) -> None:
        from pheasant.security.content_guard import validate_actions, validate_patterns

        self.actions = validate_actions(self.actions or {})
        self.custom_patterns = validate_patterns(self.custom_patterns or [])
