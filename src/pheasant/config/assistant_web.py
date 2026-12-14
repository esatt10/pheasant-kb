"""``assistant.web`` — web research beside the knowledge base (one section, one module).

Lives outside ``schema.py`` for the reason ``assistant_voice.py`` does: that
module is at its size ceiling (``tests/test_module_budget.py``), whose stated
remedy is one module per section. ``schema.py`` imports and nests it.
"""

from __future__ import annotations

from dataclasses import dataclass

from pheasant.config.model import ModelMixin

#: When an answer may look on the web (``services.web_research``).
MODES = ("off", "fallback", "always", "agentic")
#: How much of the web one agentic answer may use (``pheasant.web.arm.EFFORTS``).
EFFORTS = ("low", "medium", "high")
#: Search services ``pheasant.web.search.FACTORIES`` can build.
PROVIDERS = ("searxng",)


@dataclass
class AssistantWebSettings(ModelMixin):
    """Search the web when the knowledge base cannot answer, and keep what helped.

    ``mode`` is the region's default, which an Admin changes at runtime
    (``PUT /research/settings``, MCP ``configure_web_research``, ``@web on`` /
    ``@web off`` in the chat) and one question overrides (``web`` on
    ``POST /assistant/chat`` and MCP ``ask_knowledge_base``, ``@web`` /
    ``@noweb`` as its first word):

    ``off``       never (the default, standalone and pheasant-kb alike).
    ``fallback``  only when the knowledge base's answer cited nothing.
    ``always``    every answer also reads the web.
    ``agentic``   the web is searched inside the answer's own search loop,
                  beside the knowledge base and live sources: every search the
                  loop makes (a follow-up round's too) asks the web, pages are
                  read in parallel and cut to the passage that answers, and the
                  answer is written once. ``effort`` bounds it per answer.

    A search needs a search service. ``provider: searxng`` (the default and
    the only one) is a free, open-source metasearch instance the operator runs,
    with no account or key: its URL is ``search_url`` or the variable
    ``search_url_env`` names (``PHEASANT_WEB_SEARCH_URL``), and
    ``deploy/compose/docker-compose.web-search.yml`` starts one beside the
    stack. With none, nothing is fetched and the answer says why
    (``WEB_SEARCH_NOT_CONNECTED``), so the offline suite and a standalone
    region stay network-free by construction.

    The queries are the question's own words, nothing else from the region.
    Pages are read only from public addresses, with robots.txt honoured for
    ``user_agent`` (RFC 9309) and the limits below. ``keep`` registers the pages
    the written answer actually cited, and only those, as a web collection
    (``keep_source``), so the next question finds them in the knowledge base.
    """

    mode: str = "off"
    provider: str = "searxng"
    #: The SearXNG instance (``http://searxng:8080``); empty reads ``search_url_env``.
    search_url: str = ""
    search_url_env: str = "PHEASANT_WEB_SEARCH_URL"
    #: Search results asked for; the reader takes the first public ones.
    results_per_search: int = 6
    #: Pages read per answer, at most.
    max_pages: int = 4
    #: Characters of each page the answer reads.
    page_chars: int = 6000
    max_page_bytes: int = 2 * 1024 * 1024
    request_timeout_seconds: float = 10.0
    #: The whole search-and-read, end to end.
    total_seconds: float = 40.0
    user_agent: str = "PheasantResearch/1.0"
    keep: bool = True
    keep_source: str = "web-research"
    #: ``agentic`` only: searches and page reads one answer may make.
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
