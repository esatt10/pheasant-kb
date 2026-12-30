from __future__ import annotations

from dataclasses import dataclass, field

from pheasant.config.model import ModelMixin

OFF = "off"
PAGES = (OFF, "auto", "every")
RECORDINGS = (OFF, "words", "words_and_picture")
ONLINE = ("allowed_files", "google")
PAGE_VIDEOS = ("list", "read_allowed")
SPONSORS = ("keep", "mark", "skip")
SPEECH = ("mai", "scribe")
SPEECH_PROVIDERS = (OFF, "stub", "mai", "openai-spec")
PICTURE_PROVIDERS = (OFF, "stub", "voyage")
VISION_PROVIDERS = ("captioner", OFF, "stub")
OPENERS = ("auto", "local", "socket")

PER_KB = (
    "pages",
    "recordings",
    "online_video",
    "page_videos",
    "sponsors",
    "speech_service",
    "ask_above_dollars",
)


@dataclass
class MediaSpeechSettings(ModelMixin):
    provider: str = OFF
    base_url: str = ""
    api_key_env: str = "AZURE_FOUNDRY_API_KEY"
    model: str = "MAI-Transcribe-2.5"
    dollars_per_hour: float = 0.10
    longest_minutes: int = 115
    most_megabytes: int = 240
    fallback_url: str = "https://api.elevenlabs.io"
    fallback_key_env: str = "ELEVENLABS_API_KEY"
    fallback_model: str = "scribe_v3"
    fallback_dollars_per_hour: float = 0.32
    fallback_after_hours: float = 24.0
    timeout_seconds: float = 900.0

    def __post_init__(self) -> None:
        if self.provider not in SPEECH_PROVIDERS:
            raise ValueError(
                f"ingestion.media.speech.provider must be one of {', '.join(SPEECH_PROVIDERS)}"
            )
        if self.provider == "mai" and not self.base_url:
            raise ValueError("ingestion.media.speech.base_url is needed for provider 'mai'")


@dataclass
class MediaPictureSettings(ModelMixin):
    provider: str = OFF
    base_url: str = "https://api.voyageai.com/v1"
    api_key_env: str = "VOYAGE_API_KEY"
    model: str = "voyage-multimodal-3.5"
    dimensions: int = 1024
    dollars_per_billion_pixels: float = 0.60
    dollars_per_million_tokens: float = 0.12
    timeout_seconds: float = 60.0
    query_timeout_seconds: float = 1.0
    least_score: float = 0.0

    def __post_init__(self) -> None:
        if self.provider not in PICTURE_PROVIDERS:
            raise ValueError(
                f"ingestion.media.pictures.provider must be one of {', '.join(PICTURE_PROVIDERS)}"
            )


@dataclass
class MediaSettings(ModelMixin):
    pages: str = OFF
    recordings: str = OFF
    online_video: str = "allowed_files"
    page_videos: str = "list"
    sponsors: str = "skip"
    speech_service: str = "mai"
    ask_above_dollars: float = 5.0
    vision: str = "captioner"
    vision_model: str = ""
    speech: MediaSpeechSettings = field(default_factory=MediaSpeechSettings)
    pictures: MediaPictureSettings = field(default_factory=MediaPictureSettings)
    opener: str = "auto"
    opener_socket: str = "/run/pheasant-media/open.sock"
    opener_spool: str = "/run/pheasant-media/spool"
    most_file_gigabytes: float = 8.0
    most_minutes: int = 900
    most_pages: int = 5000
    answer_stills: int = 4
    link_refresh_days: int = 28
    largest_download_mb: int = 2048

    def __post_init__(self) -> None:
        for name, choices in (
            ("pages", PAGES),
            ("recordings", RECORDINGS),
            ("online_video", ONLINE),
            ("page_videos", PAGE_VIDEOS),
            ("sponsors", SPONSORS),
            ("speech_service", SPEECH),
            ("vision", VISION_PROVIDERS),
            ("opener", OPENERS),
        ):
            value = getattr(self, name)
            if value is False:
                value = OFF
                setattr(self, name, value)
            if value not in choices:
                raise ValueError(f"ingestion.media.{name} must be one of {', '.join(choices)}")
        if float(self.ask_above_dollars) < 0:
            raise ValueError("ingestion.media.ask_above_dollars cannot be negative")
        if not 1 <= int(self.link_refresh_days) <= 30:
            raise ValueError("ingestion.media.link_refresh_days must be between 1 and 30")

    @property
    def on(self) -> bool:
        return self.pages != OFF or self.recordings != OFF
