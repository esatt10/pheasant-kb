from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pheasant.config.model import ModelMixin

TRANSPORTS = ("auto", "direct", "relay")


@dataclass
class AssistantVoiceSettings(ModelMixin):
    enabled: bool = True
    model: str = "gpt-live-transcribe"
    max_seconds: int = 60
    base_url: str | None = None
    api_key_env: str | None = None
    language: str | None = None
    secret_ttl_seconds: int = 60
    request_timeout_seconds: float = 10.0
    transcription: dict[str, Any] = field(default_factory=dict)
    transport: str = "auto"
    max_relay_sessions: int = 16

    def __post_init__(self) -> None:
        if not 1 <= int(self.max_seconds) <= 600:
            raise ValueError("assistant.voice.max_seconds must be between 1 and 600")
        if not 10 <= int(self.secret_ttl_seconds) <= 7200:
            raise ValueError("assistant.voice.secret_ttl_seconds must be between 10 and 7200")
        if self.transport not in TRANSPORTS:
            raise ValueError(f"assistant.voice.transport must be one of {', '.join(TRANSPORTS)}")
        if not 1 <= int(self.max_relay_sessions) <= 1000:
            raise ValueError("assistant.voice.max_relay_sessions must be between 1 and 1000")
