from pheasant.mcp_server.descriptions import TOOLS
from pheasant.services.fluid_entities import Entities


def register_fluid_entity_tools(mcp, tools, anticipated):
    @mcp.tool(description=TOOLS["get_pilot_entity"])
    @anticipated
    def get_pilot_entity(knowledge_base: str, entity_id: str):
        return Entities(tools.services, knowledge_base).detail(entity_id)

    @mcp.tool(description=TOOLS["plan_pilot_entity_change"])
    @anticipated
    def plan_pilot_entity_change(
        knowledge_base: str,
        kind: str,
        entity_id: str,
        reason: str,
        expected_revision: int,
        idempotency_key: str,
        target_entity_id: str | None = None,
        mention_ids: list[str] | None = None,
    ):
        return Entities(tools.services, knowledge_base).plan(
            kind=kind,
            entity_id=entity_id,
            reason=reason,
            expected_revision=expected_revision,
            idempotency_key=idempotency_key,
            target_entity_id=target_entity_id,
            mention_ids=mention_ids,
        )

    @mcp.tool(description=TOOLS["apply_pilot_entity_change"])
    @anticipated
    def apply_pilot_entity_change(knowledge_base: str, operation_id: str, preview_token: str):
        return Entities(tools.services, knowledge_base).apply(operation_id, preview_token)

    @mcp.tool(description=TOOLS["undo_pilot_entity_change"])
    @anticipated
    def undo_pilot_entity_change(
        knowledge_base: str, operation_id: str, expected_revision: int, reason: str
    ):
        return Entities(tools.services, knowledge_base).undo(
            operation_id, expected_revision=expected_revision, reason=reason
        )
