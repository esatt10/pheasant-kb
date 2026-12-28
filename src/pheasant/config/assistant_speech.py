from __future__ import annotations

from dataclasses import dataclass

from pheasant.config.model import ModelMixin

PROVIDERS = ("elevenlabs", "openai_compatible")
DEFAULT_KEYS = {"elevenlabs": "ELEVENLABS_API_KEY", "openai_compatible": "PHEASANT_SPEECH_API_KEY"}
DEFAULT_MODELS = {"elevenlabs": "eleven_v4_turbo", "openai_compatible": "tts-1"}
DEFAULT_ADDRESSES = {"elevenlabs": "https://api.elevenlabs.io", "openai_compatible": ""}
DEFAULT_PRICES = {"elevenlabs": 40.0}


@dataclass
class AssistantSpeechSettings(ModelMixin):
    enabled: bool = True
    provider: str = "elevenlabs"
    model: str | None = None
    base_url: str | None = None
    api_key_env: str | None = None
    voice: str | None = None
    price_per_million_characters: float | None = None
    zero_retention: bool = False
    max_characters: int = 20_000
    keep_days: float = 7.0
    link_minutes: float = 5.0
    request_timeout_seconds: float = 30.0

    def __post_init__(self) -> None:
        if self.provider not in PROVIDERS:
            raise ValueError(f"assistant.speech.provider must be one of {', '.join(PROVIDERS)}")
        if not 100 <= int(self.max_characters) <= 100_000:
            raise ValueError("assistant.speech.max_characters must be between 100 and 100000")
        if not 0 < float(self.link_minutes) <= 60:
            raise ValueError("assistant.speech.link_minutes must be between 0 and 60")
        if float(self.keep_days) <= 0 or float(self.request_timeout_seconds) <= 0:
            raise ValueError("assistant.speech.keep_days and request_timeout_seconds must be > 0")
        price = self.price_per_million_characters
        if price is not None and price < 0:
            raise ValueError("assistant.speech.price_per_million_characters cannot be negative")

    @property
    def key_env(self) -> str:
        return self.api_key_env or DEFAULT_KEYS[self.provider]

    @property
    def address(self) -> str:
        return (self.base_url or DEFAULT_ADDRESSES[self.provider]).rstrip("/")

    @property
    def model_name(self) -> str:
        return self.model or DEFAULT_MODELS[self.provider]

    @property
    def price(self) -> float | None:
        if self.price_per_million_characters is not None:
            return self.price_per_million_characters
        return DEFAULT_PRICES.get(self.provider)
