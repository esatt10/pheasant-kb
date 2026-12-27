from __future__ import annotations

from dataclasses import dataclass

from pheasant.config.model import ModelMixin


@dataclass
class AssistantRerankerSettings(ModelMixin):
    mode: str = "off"
    model: str = "rerank-3-lite"
    base_url: str = "https://api.voyageai.com/v1"
    api_key_env: str = "VOYAGE_API_KEY"
    candidates: int = 20
    max_queries: int = 4
    passage_chars: int = 4000
    timeout_seconds: float = 2.5

    def __post_init__(self) -> None:
        if self.mode not in {"auto", "off"}:
            raise ValueError("assistant.reranker.mode must be 'auto' or 'off'")
        if not 2 <= int(self.candidates) <= 200:
            raise ValueError("assistant.reranker.candidates must be between 2 and 200")
        if int(self.max_queries) < 1 or int(self.passage_chars) < 200:
            raise ValueError("assistant.reranker: max_queries >= 1, passage_chars >= 200")
        if float(self.timeout_seconds) <= 0:
            raise ValueError("assistant.reranker.timeout_seconds must be positive")
