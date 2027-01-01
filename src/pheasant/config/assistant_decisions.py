from __future__ import annotations

from dataclasses import dataclass, field

from pheasant.config.model import ModelMixin

REPAIR_EFFORTS = frozenset({"none", "low", "full"})
DEFAULT_REPAIR_EFFORTS = ("low",)
DRAFT_PASSAGES = frozenset({"shared", "split"})
MAX_DRAFTS = 2


@dataclass
class AssistantDecisionsSettings(ModelMixin):
    mode: str = "beta"
    api: str = "decisions"
    model: str = "gpt-6-luna"
    base_url: str | None = None
    api_key_env: str | None = None
    timeout_seconds: float = 10.0
    gates: list[str] = field(default_factory=lambda: ["sufficiency", "followup", "accept"])
    sufficient_threshold: float = 0.25
    relevant_threshold: float = 0.2
    prune_min_keep: int = 3
    accept_threshold: float = 0.55
    citation_threshold: float | None = None
    draft_reasoning_effort: str | None = "low"
    max_repairs: int = 1
    repair_efforts: list[str] = field(default_factory=lambda: list(DEFAULT_REPAIR_EFFORTS))
    drafts: int = 1
    draft_passages: str = "shared"
    brief_drafts: bool = False
    context_tokens: int = 32_768

    def __post_init__(self) -> None:
        if int(self.context_tokens) < 4_096:
            raise ValueError("assistant.decisions.context_tokens must be at least 4096")
        if not 1 <= int(self.drafts) <= MAX_DRAFTS:
            raise ValueError(f"assistant.decisions.drafts must be between 1 and {MAX_DRAFTS}")
        if self.draft_passages not in DRAFT_PASSAGES:
            raise ValueError("assistant.decisions.draft_passages must be 'shared' or 'split'")
        if self.mode not in {"beta", "shadow", "off"}:
            raise ValueError("assistant.decisions.mode must be 'beta', 'shadow' or 'off'")
        if self.api not in {"decisions", "systemone"}:
            raise ValueError("assistant.decisions.api must be 'decisions' or 'systemone'")
        unknown = set(self.gates) - {"sufficiency", "followup", "prune", "accept"}
        if unknown:
            raise ValueError(f"assistant.decisions.gates has unknown gate(s): {sorted(unknown)}")
        for name in (
            "sufficient_threshold",
            "relevant_threshold",
            "accept_threshold",
            "citation_threshold",
        ):
            value = getattr(self, name)
            if value is None and name == "citation_threshold":
                continue
            value = float(value)
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"assistant.decisions.{name} must be between 0 and 1")
        if self.draft_reasoning_effort not in {None, "none", "low"}:
            raise ValueError(
                "assistant.decisions.draft_reasoning_effort must be 'none', 'low' or unset"
            )
        if set(self.repair_efforts) - REPAIR_EFFORTS:
            raise ValueError(
                "assistant.decisions.repair_efforts entries must be 'none', 'low' or 'full'"
            )
        if self.max_repairs < 0 or self.prune_min_keep < 1 or self.timeout_seconds <= 0:
            raise ValueError(
                "assistant.decisions: max_repairs >= 0, prune_min_keep >= 1, timeout_seconds > 0"
            )
