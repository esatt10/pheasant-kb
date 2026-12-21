from __future__ import annotations

from dataclasses import dataclass, field

from pheasant.config.model import ModelMixin

MODES = ("off", "fallback", "always", "agentic")
EFFORTS = ("low", "medium", "high")
PROVIDERS = ("searxng", "exa")
EXA_TYPES = ("lite", "auto", "deep-lite", "deep")
EXA_FEATURES = ("answers", "gtm", "websets")
OVER_CAP = ("fallback", "refuse")


@dataclass
class AssistantWebSettings(ModelMixin):
    mode: str = "off"
    provider: str = "searxng"
    search_url: str = ""
    search_url_env: str = "PHEASANT_WEB_SEARCH_URL"
    results_per_search: int = 6
    max_pages: int = 4
    page_chars: int = 6000
    max_page_bytes: int = 2 * 1024 * 1024
    request_timeout_seconds: float = 10.0
    total_seconds: float = 40.0
    user_agent: str = "PheasantResearch/1.0"
    keep: bool = True
    keep_source: str = "web-research"
    effort: str = "medium"
    providers: list[str] = field(default_factory=list)
    exa_type: str = "auto"
    exa_passages: bool = True
    exa_monthly_cap_dollars: float | None = None
    exa_over_cap: str = "fallback"
    exa_connection: str = "exa"
    exa_workspace_monthly_cap_dollars: float | None = None
    exa_features: list[str] = field(default_factory=lambda: list(EXA_FEATURES))
    exa_endpoint: str = "https://api.exa.ai"
    exa_websets_path: str = "/websets/v0/websets"
    exa_timeout_seconds: float = 15.0
    exa_log_days: int = 180

    def provider_order(self) -> list[str]:
        return list(self.providers) or [self.provider]

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"assistant.web.mode must be one of {', '.join(MODES)}")
        if self.provider == "brave":
            raise ValueError(
                "assistant.web.provider 'brave' was removed: web research uses a free "
                "search service now. Set provider: searxng and search_url (or "
                "PHEASANT_WEB_SEARCH_URL); see docs/how-to/web-research.md"
            )
        if self.provider not in PROVIDERS:
            raise ValueError(f"assistant.web.provider must be one of {', '.join(PROVIDERS)}")
        if not 1 <= int(self.results_per_search) <= 20:
            raise ValueError("assistant.web.results_per_search must be between 1 and 20")
        if not 1 <= int(self.max_pages) <= 10:
            raise ValueError("assistant.web.max_pages must be between 1 and 10")
        if not 500 <= int(self.page_chars) <= 40000:
            raise ValueError("assistant.web.page_chars must be between 500 and 40000")
        if not 1.0 <= float(self.total_seconds) <= 300.0:
            raise ValueError("assistant.web.total_seconds must be between 1 and 300")
        if self.effort not in EFFORTS:
            raise ValueError(f"assistant.web.effort must be one of {', '.join(EFFORTS)}")
        if not str(self.keep_source or "").strip():
            raise ValueError("assistant.web.keep_source must name a source")
        for name in self.providers:
            if name == "brave":
                raise ValueError(
                    "assistant.web.providers 'brave' was removed: use searxng or exa; "
                    "see docs/how-to/web-research.md"
                )
            if name not in PROVIDERS:
                raise ValueError(
                    f"assistant.web.providers items must be one of {', '.join(PROVIDERS)}"
                )
        if len(set(self.providers)) != len(self.providers):
            raise ValueError("assistant.web.providers must not repeat a provider")
        if self.exa_type not in EXA_TYPES:
            raise ValueError(f"assistant.web.exa_type must be one of {', '.join(EXA_TYPES)}")
        if self.exa_over_cap not in OVER_CAP:
            raise ValueError(f"assistant.web.exa_over_cap must be one of {', '.join(OVER_CAP)}")
        for cap, label in (
            (self.exa_monthly_cap_dollars, "exa_monthly_cap_dollars"),
            (self.exa_workspace_monthly_cap_dollars, "exa_workspace_monthly_cap_dollars"),
        ):
            if cap is not None and float(cap) < 0:
                raise ValueError(f"assistant.web.{label} must be 0 or more")
        for name in self.exa_features:
            if name not in EXA_FEATURES:
                raise ValueError(
                    f"assistant.web.exa_features items must be one of {', '.join(EXA_FEATURES)}"
                )
        if not str(self.exa_connection or "").strip():
            raise ValueError("assistant.web.exa_connection must name a connection")
        if not str(self.exa_endpoint).startswith("https://"):
            raise ValueError("assistant.web.exa_endpoint must be an https:// URL")
        if not 1.0 <= float(self.exa_timeout_seconds) <= 60.0:
            raise ValueError("assistant.web.exa_timeout_seconds must be between 1 and 60")
        if not 1 <= int(self.exa_log_days) <= 3660:
            raise ValueError("assistant.web.exa_log_days must be between 1 and 3660")
