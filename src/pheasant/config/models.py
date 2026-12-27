from __future__ import annotations

from dataclasses import dataclass, field

from pheasant.config.model import ModelMixin


@dataclass
class ChatModelSettings(ModelMixin):
    id: str = ""
    label: str = ""
    family: str = ""
    provider: str = "openai"
    model: str = ""
    base_url: str | None = None
    api_key_env: str | None = None
    description: str = ""
    reasoning_level: str | None = None
    max_output_tokens: int | None = None
    input_price: float | None = None
    output_price: float | None = None
    cached_input_price: float | None = None

    def __post_init__(self) -> None:
        if self.reasoning_level not in (None, "low", "medium", "high"):
            raise ValueError("models.chat.reasoning_level must be low, medium, high or unset")


@dataclass
class DecisionModelSettings(ModelMixin):
    id: str = ""
    label: str = ""
    family: str = ""
    api: str = "decisions"
    model: str = ""
    base_url: str | None = None
    api_key_env: str | None = None
    description: str = ""
    sufficient_threshold: float | None = None
    relevant_threshold: float | None = None
    accept_threshold: float | None = None
    citation_threshold: float | None = None
    input_price: float | None = None
    output_price: float | None = None
    cached_input_price: float | None = None


@dataclass
class EmbeddingModelSettings(ModelMixin):
    id: str = ""
    label: str = ""
    family: str = ""
    provider: str = "openai-spec"
    model: str = ""
    base_url: str | None = None
    api_key_env: str | None = None
    dimensions: int | None = None
    description: str = ""
    input_price: float | None = None


@dataclass
class ModelsSettings(ModelMixin):
    chat: list[ChatModelSettings] = field(default_factory=list)
    default_chat: str | None = None
    decisions: list[DecisionModelSettings] = field(default_factory=list)
    default_decision: str | None = None
    embeddings: list[EmbeddingModelSettings] = field(default_factory=list)
    default_embedding: str | None = None
    selectable: bool = True
    currency: str = "USD"
    monthly_spend_limit: float | None = 500.0
    deep_answer_spend_limit: float | None = 5.0

    def __post_init__(self) -> None:
        if self.monthly_spend_limit is not None and float(self.monthly_spend_limit) < 0:
            raise ValueError("models.monthly_spend_limit must be zero or more, or null")
        if self.deep_answer_spend_limit is not None and float(self.deep_answer_spend_limit) < 0:
            raise ValueError("models.deep_answer_spend_limit must be zero or more, or null")
        for kind, entries, default in (
            ("chat", self.chat, self.default_chat),
            ("decisions", self.decisions, self.default_decision),
            ("embeddings", self.embeddings, self.default_embedding),
        ):
            ids = [str(entry.id) for entry in entries]
            if any(not i for i in ids):
                raise ValueError(f"models.{kind}: every entry needs an id")
            if len(set(ids)) != len(ids):
                raise ValueError(f"models.{kind}: ids must be unique")
            if default and default not in ids:
                raise ValueError(
                    f"models.{kind}: default {default!r} is not one of {', '.join(ids) or '(none)'}"
                )
