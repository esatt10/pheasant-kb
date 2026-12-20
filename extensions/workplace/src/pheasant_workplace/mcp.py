"""MCP adapter: the channel bindings and notice delivery an agent may set."""

from __future__ import annotations

from typing import Any

from pheasant_workplace import service
from pheasant_workplace.descriptions import TOOLS


def register_workplace_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    services = tools.services

    @mcp.tool(description=TOOLS["list_workplace_bindings"])
    @anticipated
    def list_workplace_bindings(knowledge_base: str) -> dict:
        """Slack and Teams channels bound to a knowledge base, with their sources."""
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
        """Bind a Slack or Teams channel: @pheasant there answers from these sources only."""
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
        """Remove a channel's binding."""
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
        """Send your watch and gap notices to your linked Slack or Teams account.

        kinds: watch_change, watch_notice, gap_assigned ([] stops them).
        Quiet hours are HH:MM in tz.
        """
        return service.set_delivery(
            services, platform, kinds=kinds, quiet_start=quiet_start, quiet_end=quiet_end, tz=tz
        )
