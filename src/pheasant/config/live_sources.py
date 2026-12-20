"""Live sources: another system searched at question time (one module per section).

A live source is a source of type ``live``: an MCP server (or a plain HTTP
search endpoint) that pheasant asks when a question is asked, instead of
copying its content first. Lives outside ``schema.py`` for the reason
``assistant_voice.py`` does: that module is at its size ceiling.

``sources[].live`` (:class:`LiveSourceSettings`) says how to reach one source;
``search.live`` (:class:`LiveSearchSettings`) is the region-wide switch and
the limits every live call is held to. An operator's runtime change to the
switch is a ``region_settings`` row laid over ``search.live``
(``services/live_sources.py``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pheasant.config.model import ModelMixin

#: ``mcp``: an MCP server's search (and fetch) tools over streamable HTTP.
#: ``api_search``: an HTTP GET whose URL holds ``{query}`` and answers JSON.
#: ``pheasant_region``: a peer Pheasant region over ``POST /search``.
#: ``auto``: ``api_search`` when the endpoint holds ``{query}``, else ``mcp``.
ADAPTERS = ("auto", "mcp", "api_search", "pheasant_region")
#: ``live``: asked at question time, nothing kept. ``keep_cited``: as live, and
#: a cited result can be kept (indexed as a document of the source).
#: ``sync_selected``: as keep_cited, and kept items are re-read on each sync.
MODES = ("live", "keep_cited", "sync_selected")
#: Whether live sources join a search by default: ``include`` or ``exclude``.
DEFAULTS = ("include", "exclude")


@dataclass
class LiveSourceSettings(ModelMixin):
    """How one live source is reached. The address is ``connector.api_endpoint``
    and its credential ``connector.connection`` (or ``api_key_env``), as for an
    ``api`` source, so connections and request headers work unchanged."""

    adapter: str = "auto"
    mode: str = "keep_cited"
    #: The ``@key`` that scopes a question to this source. Set at registration
    #: from the source's name (``services.live_sources.key_for``).
    key: str | None = None
    #: The tool that searches; ``None`` picks the read tool named like search.
    search_tool: str | None = None
    #: The tool that reads one result whole; ``None`` picks one named fetch/get/read.
    fetch_tool: str | None = None
    #: Extra arguments sent with every search call (a team id, a project key).
    arguments: dict[str, Any] = field(default_factory=dict)
    #: The tools pheasant may call. Empty: every tool the server lists that the
    #: read policy admits (``federation.policy``); a write tool is never called.
    tools: list[str] = field(default_factory=list)
    #: ``None`` takes ``search.live``'s value.
    max_results: int | None = None
    timeout_seconds: float | None = None
    #: ``shared`` uses the source's connection; ``delegated`` requires the calling
    #: user's own connected account and refuses with ``auth_required`` otherwise.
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
    """The region's switch for live sources and the limits on every call."""

    #: Off: no live source is asked, by any surface. An operator can change it
    #: at runtime (``PUT /live-sources/settings``, MCP ``live_sources``).
    enabled: bool = True
    #: Whether a search with no ``live`` argument asks live sources.
    default: str = "include"
    #: One source's deadline. A source that has not answered is reported
    #: ``timeout`` and the search answers with what the rest returned.
    timeout_seconds: float = 2.5
    #: Results kept from one source per search.
    max_results: int = 8
    #: Calls one process makes to one source per minute; past it the source is
    #: reported ``rate_limited`` and not asked.
    calls_per_minute: int = 60

    def __post_init__(self) -> None:
        if self.default not in DEFAULTS:
            raise ValueError(f"search.live.default must be one of {', '.join(DEFAULTS)}")
