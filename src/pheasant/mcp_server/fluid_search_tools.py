"""Opt-in composition search for MCP workspace and pinned endpoints."""

from pheasant.mcp_server import kb_endpoints
from pheasant.services import builder_concepts, builder_questions, fluid, fluid_search, kb_scope


def register_fluid_search_tools(mcp, tools, anticipated):
    def question_call(operation, **kwargs):
        endpoint = kb_endpoints.current()
        if endpoint is None or endpoint.kind != "workspace":
            raise ValueError("builder questions require the workspace MCP endpoint")
        with kb_scope.searching_across(endpoint.knowledge_bases):
            service, actor = fluid.builder_context(tools.services)
            return operation(service, actor, origins=set(endpoint.knowledge_bases), **kwargs)

    @mcp.tool()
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

    @mcp.tool()
    @anticipated
    def get_question_companion(
        artifact_id: str, composition_id: str | None = None, expression: dict | None = None
    ):
        """Get one authorized companion in a Builder selection."""
        return question_call(
            builder_questions.get_question_companion,
            artifact_id=artifact_id,
            composition_id=composition_id,
            expression=expression,
        )

    @mcp.tool()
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

    @mcp.tool()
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

    @mcp.tool()
    @anticipated
    def search_composition(
        composition_v1: bool,
        composition_id: str,
        query: str,
        limit: int = 10,
        idempotency_key: str | None = None,
    ):
        """Search an authorized composition using indexed lexical retrieval."""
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
                idempotency_key=idempotency_key,
            )
