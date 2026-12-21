from __future__ import annotations

from typing import Any

from pheasant_capture import service
from pheasant_capture.descriptions import TOOLS


def register_capture_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    services = tools.services

    @mcp.tool(description=TOOLS["capture_page"])
    @anticipated
    def capture_page(
        url: str,
        title: str = "",
        html: str | None = None,
        markdown: str | None = None,
        text: str | None = None,
        note: str = "",
        highlights: list[Any] | None = None,
        knowledge_base: str | None = None,
        private: bool | None = None,
    ) -> dict:
        return service.capture(
            services,
            service.CaptureRequest(
                url=url,
                title=title,
                html=html,
                markdown=markdown,
                text=text,
                note=note,
                highlights=service.highlights_of(highlights),
                knowledge_base=knowledge_base,
                private=private,
            ),
        )

    @mcp.tool(description=TOOLS["list_captures"])
    @anticipated
    def list_captures(
        origin: str | None = None,
        url: str | None = None,
        knowledge_base: str | None = None,
        limit: int = 50,
    ) -> dict:
        return service.list_captures(
            services, origin=origin, url=url, knowledge_base=knowledge_base, limit=limit
        )

    @mcp.tool(description=TOOLS["get_capture"])
    @anticipated
    def get_capture(capture_id: str) -> dict:
        return service.get_capture(services, capture_id)

    @mcp.tool(description=TOOLS["add_page"])
    @anticipated
    def add_page(
        url: str, markdown: str, knowledge_base: str | None = None, title: str = ""
    ) -> dict:
        return service.add_page(services, url, markdown, knowledge_base, title)
