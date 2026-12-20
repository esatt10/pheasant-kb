from __future__ import annotations

from typing import Any

from pheasant_workplace import service
from pheasant_workplace.descriptions import TOOLS


def register_workplace_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    services = tools.services

    @mcp.tool(description=TOOLS["list_workplace_bindings"])
    @anticipated
    def list_workplace_bindings(knowledge_base: str) -> dict:
        return service.list_bindings(services)

    @mcp.tool(description=TOOLS["bind_workplace_channel"])
    @anticipated
    def bind_workplace_channel(
        knowledge_base: str,
        platform: str,
        channel_id: str,
        sources: list[str] | None = None,
        label: str = "",
        save_source: str | None = None,
    ) -> dict:
        return service.bind_channel(
            services,
            platform,
            channel_id,
            label=label,
            knowledge_base=knowledge_base,
            sources=sources or [],
            save_source=save_source,
        )

    @mcp.tool(description=TOOLS["unbind_workplace_channel"])
    @anticipated
    def unbind_workplace_channel(knowledge_base: str, platform: str, channel_id: str) -> dict:
        return service.unbind_channel(services, platform, channel_id)

    @mcp.tool(description=TOOLS["set_notice_delivery"])
    @anticipated
    def set_notice_delivery(
        knowledge_base: str,
        platform: str,
        kinds: list[str] | None = None,
        quiet_start: str | None = None,
        quiet_end: str | None = None,
        tz: str | None = None,
    ) -> dict:
        return service.set_delivery(
            services, platform, kinds=kinds, quiet_start=quiet_start, quiet_end=quiet_end, tz=tz
        )
