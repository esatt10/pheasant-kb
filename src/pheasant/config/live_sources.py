from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pheasant.config.model import ModelMixin

ADAPTERS = ("auto", "mcp", "api_search", "pheasant_region", "a2a")
MODES = ("live", "keep_cited", "sync_selected")
DEFAULTS = ("include", "exclude")


@dataclass
class LiveSourceSettings(ModelMixin):
    adapter: str = "auto"
    mode: str = "keep_cited"
    key: str | None = None
    search_tool: str | None = None
    fetch_tool: str | None = None
    arguments: dict[str, Any] = field(default_factory=dict)
    tools: list[str] = field(default_factory=list)
    max_results: int | None = None
    timeout_seconds: float | None = None
    auth_mode: str = "shared"
    acl_check: bool = True

    def __post_init__(self) -> None:
        if self.adapter not in ADAPTERS:
            raise ValueError(f"live.adapter must be one of {', '.join(ADAPTERS)}")
        if self.mode not in MODES:
            raise ValueError(f"live.mode must be one of {', '.join(MODES)}")
        if self.auth_mode not in ("shared", "delegated"):
            raise ValueError("live.auth_mode must be 'shared' or 'delegated'")


@dataclass
class LiveSearchSettings(ModelMixin):
    enabled: bool = True
    default: str = "include"
    timeout_seconds: float = 2.5
    max_results: int = 8
    calls_per_minute: int = 60

    def __post_init__(self) -> None:
        if self.default not in DEFAULTS:
            raise ValueError(f"search.live.default must be one of {', '.join(DEFAULTS)}")
