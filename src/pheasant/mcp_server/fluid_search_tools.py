"""Opt-in composition search for MCP workspace and pinned endpoints."""

from pheasant.mcp_server import kb_endpoints
from pheasant.mcp_server.descriptions import TOOLS
from pheasant.services import builder_concepts, builder_questions, fluid, fluid_search, kb_scope


def register_fluid_search_tools(mcp, tools, anticipated):
    from pheasant.mcp_server.companion_delivery import register_delivery

    register_delivery(mcp, tools, anticipated)

    def question_call(operation, **kwargs):
        endpoint = kb_endpoints.current()
        if endpoint is None or endpoint.kind != "workspace":
            raise ValueError("builder questions require the workspace MCP endpoint")
        with kb_scope.searching_across(endpoint.knowledge_bases):
            service, actor = fluid.builder_context(tools.services)
            return operation(service, actor, origins=set(endpoint.knowledge_bases), **kwargs)

    @mcp.tool(description=TOOLS["list_question_companions"])
    @anticipated
    def list_question_companions(
        composition_id: str | None = None,
        expression: dict | None = None,
        limit: int = 25,
        cursor: str | None = None,
    ):
        """List authorized companions in a saved or draft Builder selection."""
        return question_call(
            builder_questions.list_question_companions,
            composition_id=composition_id,
            expression=expression,
            limit=limit,
            cursor=cursor,
        )

    @mcp.tool(description=TOOLS["get_question_companion"])
    @anticipated
    def get_question_companion(
        artifact_id: str | None = None,
        composition_id: str | None = None,
        expression: dict | None = None,
        question_id: str | None = None,
        target: dict | None = None,
    ):
        """Get one authorized document companion or inspect a current question."""
        if bool(artifact_id) == bool(question_id):
            raise ValueError("provide exactly one of artifact_id or question_id")
        if question_id:
            return question_call(
                builder_questions.inspect_question,
                question_id=question_id,
                composition_id=composition_id,
                expression=expression,
                target=target,
            )
        return question_call(
            builder_questions.get_question_companion,
            artifact_id=artifact_id,
            composition_id=composition_id,
            expression=expression,
        )

    @mcp.tool(description=TOOLS["list_builder_questions"])
    @anticipated
    def list_builder_questions(
        composition_id: str | None = None,
        expression: dict | None = None,
        limit: int = 25,
        cursor: str | None = None,
        query: str | None = None,
        target: dict | None = None,
    ):
        """List questions backed by currently authorized Builder documents."""
        return question_call(
            builder_questions.list_builder_questions,
            composition_id=composition_id,
            expression=expression,
            limit=limit,
            cursor=cursor,
            query=query,
            target=target,
        )

    @mcp.tool(description=TOOLS["start_question_companion_job"])
    @anticipated
    def start_question_companion_job(
        artifact_ids: list[str],
        action: str,
        idempotency_key: str,
        composition_id: str | None = None,
        expression: dict | None = None,
    ):
        """Request bounded regeneration for authorized current documents."""
        return question_call(
            builder_questions.start_job,
            artifact_ids=artifact_ids,
            action=action,
            idempotency_key=idempotency_key,
            composition_id=composition_id,
            expression=expression,
        )

    @mcp.tool(description=TOOLS["search_builder_concepts"])
    @anticipated
    def search_builder_concepts(
        query: str,
        depth: str,
        knowledge_bases: list[str],
        files: list[dict[str, str]],
        limit: int = 10,
    ):
        """Find authorized files by metadata or indexed full text."""
        endpoint = kb_endpoints.current()
        if endpoint is None or endpoint.kind != "workspace":
            raise ValueError("builder search requires the workspace MCP endpoint")
        with kb_scope.searching_across(endpoint.knowledge_bases):
            service, actor = fluid.builder_context(tools.services)
            return builder_concepts.search(
                service, actor, query, depth, knowledge_bases, files, limit
            )

    @mcp.tool(description=TOOLS["search_composition"])
    @anticipated
    def search_composition(
        composition_v1: bool,
        composition_id: str | None = None,
        query: str = "",
        limit: int = 10,
        idempotency_key: str | None = None,
        expression: dict | None = None,
        target: dict | None = None,
    ):
        """Search an authorized composition or draft expression using indexed retrieval."""
        if composition_v1 is not True:
            raise ValueError("composition_v1 must be true")
        endpoint = kb_endpoints.current()
        if endpoint is None or endpoint.kind != "workspace":
            raise ValueError("composition tools require the workspace MCP endpoint")
        origins = set(endpoint.knowledge_bases)
        with kb_scope.searching_across(endpoint.knowledge_bases):
            service, actor = fluid.builder_context(tools.services)
            return fluid_search.search(
                service,
                actor,
                composition_id,
                query,
                limit,
                origins=origins,
                expression=expression,
                target=target,
                idempotency_key=idempotency_key,
            )
