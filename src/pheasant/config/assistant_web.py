from __future__ import annotations

from dataclasses import dataclass

from pheasant.config.model import ModelMixin

MODES = ("off", "fallback", "always", "agentic")
EFFORTS = ("low", "medium", "high")
PROVIDERS = ("searxng",)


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
