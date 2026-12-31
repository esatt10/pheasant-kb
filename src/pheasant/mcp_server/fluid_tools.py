from contextlib import contextmanager
from typing import Any

from pheasant.mcp_server import kb_endpoints
from pheasant.mcp_server.descriptions import TOOLS
from pheasant.services import builder_canvas, builder_models, builder_summary, fluid, kb_scope


@contextmanager
def _workspace_scope(enabled):
    if enabled is not True:
        raise ValueError("composition_v1 must be true")
    endpoint = kb_endpoints.current()
    if endpoint is None or endpoint.kind != "workspace":
        raise ValueError("composition tools require the workspace MCP endpoint")
    with kb_scope.searching_across(endpoint.knowledge_bases):
        yield


@contextmanager
def _workspace(tools, enabled, *, building=False):
    with _workspace_scope(enabled):
        yield (fluid.building_context if building else fluid.builder_context)(tools.services)


def register_fluid_tools(mcp, tools, anticipated):
    @mcp.tool(description=TOOLS["knowledge_builder_canvas"])
    @anticipated
    def knowledge_builder_canvas(
        kind: str, kb: str, layout: dict[str, Any] | None = None, expected: int | None = None
    ):
        with _workspace(tools, True) as (service, actor):
            return builder_canvas.canvas(service, actor, kind, kb, layout, expected)

    @mcp.tool(description=TOOLS["summarize_builder_file"])
    @anticipated
    def summarize_builder_file(
        composition_v1: bool, knowledge_base: str, source: str, path: str, id: str
    ) -> dict:
        with _workspace_scope(composition_v1):
            return builder_summary.summarize(tools.services, knowledge_base, source, path, id)

    @mcp.tool(description=TOOLS["list_compositions"])
    @anticipated
    def list_compositions(composition_v1: bool) -> dict:
        with _workspace(tools, composition_v1) as (service, actor):
            return {"compositions": service.list(actor)}

    @mcp.tool(description=TOOLS["plan_composition"])
    @anticipated
    def plan_composition(
        composition_v1: bool,
        changes: dict[str, dict[str, Any]],
        expected: dict[str, int],
        idempotency_key: str,
        bounds: list[tuple[str, str]] | None = None,
    ) -> dict:
        with _workspace(tools, composition_v1, building=True) as (service, actor):
            builder_models.check_names(tools.services, changes, expected)
            operation = service.plan(actor, changes, expected, idempotency_key, bounds)
            return {"plan_id": operation, **service.preview(actor, operation)}

    @mcp.tool(description=TOOLS["apply_composition"])
    @anticipated
    def apply_composition(composition_v1: bool, plan_id: str, preview_token: str) -> dict:
        with _workspace(tools, composition_v1, building=True) as (service, actor):
            return service.apply(actor, plan_id, preview_token)

    @mcp.tool(description=TOOLS["explain_composition"])
    @anticipated
    def explain_composition(composition_v1: bool, composition_id: str) -> dict:
        with _workspace(tools, composition_v1) as (service, actor):
            return service.explain(actor, composition_id)

    @mcp.tool(description=TOOLS["undo_composition"])
    @anticipated
    def undo_composition(composition_v1: bool, operation_id: str, idempotency_key: str) -> dict:
        with _workspace(tools, composition_v1, building=True) as (service, actor):
            return service.undo(actor, operation_id, idempotency_key)
