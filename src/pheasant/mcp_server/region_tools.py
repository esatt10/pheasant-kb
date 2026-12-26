from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class RegionTools:
    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def get_region_status(self, knowledge_base: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import region_status

        return region_status.region_status(self.services)

    def region_upkeep(
        self, knowledge_base: str, action: str = "preview", item_id: str | None = None
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import upkeep
        from pheasant.services.errors import InvalidRequest
        from pheasant.services.upkeep_errors import PersonNeeded

        if action == "preview":
            return {**upkeep.look(self.services), "approve_at": upkeep.LINK}
        if action == "held":
            found = upkeep.describe(self.services)
            return {key: found[key] for key in ("held", "held_bytes", "restored", "receipts")}
        if action == "restore":
            if not item_id:
                raise InvalidRequest("restore needs item_id, from action held")
            return upkeep.restore(self.services, item_id)
        if action in ("apply", "remove"):
            raise PersonNeeded(upkeep.LINK)
        raise InvalidRequest("action must be preview, held or restore")

    def get_region_controls(self, knowledge_base: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import region_controls

        return region_controls.describe(self.services)

    def set_region_controls(
        self,
        knowledge_base: str,
        suspended: bool | None = None,
        reason: str | None = None,
        monthly_spend_limit: float | str | None = None,
        deep_answer_spend_limit: float | str | None = None,
        max_concurrent_deep_answers: int | str | None = None,
        max_concurrent_answers: int | str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import region_controls

        changes: dict[str, Any] = {}
        if suspended is not None:
            changes["suspended"] = suspended
        if reason is not None:
            changes["reason"] = reason
        for name, value in (
            ("monthly_spend_limit", monthly_spend_limit),
            ("deep_answer_spend_limit", deep_answer_spend_limit),
            ("max_concurrent_deep_answers", max_concurrent_deep_answers),
            ("max_concurrent_answers", max_concurrent_answers),
        ):
            if value is not None:
                default = str(value).strip().lower() == "default"
                changes[name] = None if default else value
        return region_controls.update(self.services, changes)

    def get_telemetry_status(self, knowledge_base: str, window_hours: float = 24) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import telemetry_status

        return telemetry_status.describe(self.services, window_hours)

    def test_telemetry_destination(self, knowledge_base: str, destination: str) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import telemetry_status

        return telemetry_status.test(self.services, destination)


def register_region_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    @mcp.tool(description=TOOLS["get_region_status"])
    @anticipated
    def get_region_status(knowledge_base: str) -> dict:
        return tools.get_region_status(knowledge_base)

    @mcp.tool(description=TOOLS["region_upkeep"])
    @anticipated
    def region_upkeep(
        knowledge_base: str, action: str = "preview", item_id: str | None = None
    ) -> dict:
        return tools.region_upkeep(knowledge_base, action, item_id)

    @mcp.tool(description=TOOLS["get_region_controls"])
    @anticipated
    def get_region_controls(knowledge_base: str) -> dict:
        return tools.get_region_controls(knowledge_base)

    @mcp.tool(description=TOOLS["set_region_controls"])
    @anticipated
    def set_region_controls(
        knowledge_base: str,
        suspended: bool | None = None,
        reason: str | None = None,
        monthly_spend_limit: float | str | None = None,
        deep_answer_spend_limit: float | str | None = None,
        max_concurrent_deep_answers: int | str | None = None,
        max_concurrent_answers: int | str | None = None,
    ) -> dict:
        return tools.set_region_controls(
            knowledge_base,
            suspended,
            reason,
            monthly_spend_limit,
            deep_answer_spend_limit,
            max_concurrent_deep_answers,
            max_concurrent_answers,
        )

    @mcp.tool(description=TOOLS["get_telemetry_status"])
    @anticipated
    def get_telemetry_status(knowledge_base: str, window_hours: float = 24) -> dict:
        return tools.get_telemetry_status(knowledge_base, window_hours)

    @mcp.tool(description=TOOLS["test_telemetry_destination"])
    @anticipated
    def test_telemetry_destination(knowledge_base: str, destination: str) -> dict:
        return tools.test_telemetry_destination(knowledge_base, destination)
