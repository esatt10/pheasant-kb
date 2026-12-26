from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS
from pheasant.mcp_server.region_tools import RegionTools
from pheasant.mcp_server.sync_pipeline_tools import SyncPipelineTools


class SyncControlTools(SyncPipelineTools, RegionTools):
    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def cancel_sync(
        self,
        knowledge_base: str,
        source_name: str,
        reason: str | None = None,
        requested_by: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import sync_control

        return sync_control.cancel_sync(
            self.services,
            sync_control.CancelSyncRequest(
                source_name=source_name,
                knowledge_base=knowledge_base,
                requested_by=requested_by or "mcp",
                reason=reason or "",
            ),
        )

    def wait_for_sync(
        self,
        knowledge_base: str,
        source_name: str,
        since: str | None = None,
        timeout_seconds: float = 30.0,
        until: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import sync_wait

        return sync_wait.wait_for_sync(
            self.services,
            sync_wait.WaitRequest(
                source_name=source_name,
                knowledge_base=knowledge_base,
                since=since,
                timeout_seconds=timeout_seconds,
                until=until,
            ),
        )

    def wait_for_visible(
        self,
        knowledge_base: str,
        token: str,
        timeout_seconds: float = 30.0,
        until: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import visibility

        return visibility.wait_for_visible(
            self.services,
            token,
            knowledge_base=knowledge_base,
            timeout_seconds=timeout_seconds,
            until=until,
        )


def register_sync_control_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["cancel_sync"])
    @anticipated
    def cancel_sync(
        knowledge_base: str,
        source_name: str,
        reason: str | None = None,
        requested_by: str | None = None,
    ) -> dict:
        return tools.cancel_sync(knowledge_base, source_name, reason, requested_by)

    @mcp.tool(description=TOOLS["wait_for_sync"])
    @anticipated
    def wait_for_sync(
        knowledge_base: str,
        source_name: str,
        since: str | None = None,
        timeout_seconds: float = 30.0,
        until: str | None = None,
    ) -> dict:
        return tools.wait_for_sync(knowledge_base, source_name, since, timeout_seconds, until)

    @mcp.tool(description=TOOLS["wait_for_visible"])
    @anticipated
    def wait_for_visible(
        knowledge_base: str,
        token: str,
        timeout_seconds: float = 30.0,
        until: str | None = None,
    ) -> dict:
        return tools.wait_for_visible(knowledge_base, token, timeout_seconds, until)
