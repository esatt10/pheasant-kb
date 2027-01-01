from __future__ import annotations

import base64
import json
from functools import cache, partial
from pathlib import Path
from typing import Any

from pheasant.assistant import after_answer
from pheasant.mcp_server import agent_tools
from pheasant.mcp_server.compose_tools import ComposeTools
from pheasant.mcp_server.descriptions import RESOURCES, TOOLS
from pheasant.mcp_server.research_tools import ResearchTools

APP_URI = "ui://pheasant/knowledge-view.html"
APP_MIME = "text/html;profile=mcp-app"
APP_PATH = Path(__file__).parent / "apps" / "knowledge_view.html"


@cache
def app_html() -> str:
    return APP_PATH.read_text(encoding="utf-8")


def app_meta() -> dict[str, Any]:
    return {"ui": {"resourceUri": APP_URI}, "ui/resourceUri": APP_URI}


class AssistantTools(ComposeTools, ResearchTools):
    config: Any
    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def ask_knowledge_base(
        self,
        knowledge_base: str,
        question: str,
        workflow: str | None = None,
        mode: str = "hybrid",
        max_results: int = 8,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        options: dict | None = None,
        source_types: list[str] | None = None,
        exclude_source_types: list[str] | None = None,
        artifact_policy: Any = None,
        history: list[dict] | None = None,
        depth: str | None = None,
        visual: str | None = None,
        path_prefix: str | None = None,
        exclude_documents: list[str] | None = None,
        current_document: str | None = None,
        current_directory: str | None = None,
        intent: str | None = None,
        source_names: list[str] | None = None,
        artifacts: Any = None,
        save: bool | None = None,
        conversation_id: str | None = None,
        on_step: Any = None,
        on_passages: Any = None,
        model: str | None = None,
        decision_model: str | None = None,
        model_routing: dict | None = None,
        attachments: list[str] | None = None,
        live: str | None = None,
        web: str | bool | None = None,
        reuse: str | None = None,
        knowledge_bases: list[str] | None = None,
        composition_v1: bool = False,
        include_sponsors: bool | None = None,
        as_of: str | None = None,
    ) -> dict:
        if not knowledge_bases and not composition_v1:
            self._require_knowledge_base(knowledge_base)
        from pheasant.services import assistant as assistant_service

        with after_answer.bound(after_answer.After(on_passages=on_passages)):
            return assistant_service.answer(
                self.services,
                assistant_service.AnswerRequest(
                    question=question,
                    knowledge_base=knowledge_base,
                    mode=mode,
                    max_results=max_results,
                    source_name=source_name,
                    source_types=source_types,
                    exclude_source_types=exclude_source_types,
                    principal=principal,
                    principal_groups=principal_groups,
                    workflow=workflow,
                    options=options,
                    memory=artifact_policy,
                    history=history if history is not None else [],
                    depth=depth,
                    visual=visual,
                    path_prefix=path_prefix,
                    exclude_documents=exclude_documents,
                    current_document=current_document,
                    current_directory=current_directory,
                    intent=intent,
                    source_names=source_names,
                    artifacts=artifacts,
                    save=save,
                    conversation_id=conversation_id,
                    channel="mcp",
                    model=model,
                    decision_model=decision_model,
                    model_routing=model_routing,
                    attachments=attachments,
                    live=live,
                    web=web,
                    reuse=reuse,
                    as_of=as_of,
                    knowledge_bases=knowledge_bases,
                    composition_v1=composition_v1,
                    include_sponsors=include_sponsors,
                ),
                on_step=on_step,
            )

    def create_visual(
        self,
        knowledge_base: str,
        request: str,
        node_ids: list[str] | None = None,
        kind: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        source_name: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import assistant as assistant_service

        return assistant_service.visualize(
            self.services,
            assistant_service.VisualRequest(
                request=request,
                node_ids=list(node_ids or []),
                kind=kind,
                knowledge_base=knowledge_base,
                principal=principal,
                principal_groups=principal_groups,
                source_name=source_name,
            ),
        )

    def assess_evidence(
        self,
        knowledge_base: str,
        question: str,
        passages: list[Any],
        intent: str | None = None,
        answer: str | None = None,
        relevance: bool = True,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import assistant as assistant_service

        return assistant_service.assess_evidence(
            self.services,
            assistant_service.AssessRequest(
                question=question,
                passages=passages,
                knowledge_base=knowledge_base,
                intent=intent,
                answer=answer,
                relevance=relevance,
            ),
        )

    def get_image(
        self,
        knowledge_base: str,
        node_id: str,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        still: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        if still:
            from pheasant.services import media_view

            seen = media_view.still(
                self.services,
                media_view.PlaceRequest(
                    document=node_id,
                    knowledge_base=knowledge_base,
                    principal=principal,
                    principal_groups=principal_groups,
                ),
                still,
            )
            data = base64.b64encode(seen.pop("path").read_bytes()).decode("ascii")
            return {**seen, "still": still, "data": data}
        from pheasant.services.media import MediaRequest, get_media

        found = get_media(
            self.services,
            MediaRequest(
                node_id=node_id,
                knowledge_base=knowledge_base,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )
        content = found.pop("content")
        return {**found, "data": base64.b64encode(content).decode("ascii")}


def image_result(found: dict) -> Any:
    import mcp.types as types

    metadata = {key: value for key, value in found.items() if key != "data"}
    return types.CallToolResult(
        content=[
            types.ImageContent(type="image", data=found["data"], mime_type=found["mime_type"]),
            types.TextContent(type="text", text=json.dumps(metadata)),
        ],
        structured_content=metadata,
    )


def register_assistant_tools(
    mcp: Any, tools: Any, anticipated: Any, anticipated_resource: Any
) -> None:
    @mcp.resource(
        APP_URI,
        name="pheasant-knowledge-view",
        description="Renders pheasant answers, grounded diagrams and indexed images.",
        mime_type=APP_MIME,
        meta={"ui": {"prefersBorder": True, "csp": {"connectDomains": [], "resourceDomains": []}}},
    )
    @anticipated_resource
    def knowledge_view() -> str:
        return app_html()

    from pheasant.mcp_server.artifact_tools import register_artifact_tools

    register_artifact_tools(mcp, tools, anticipated, anticipated_resource)

    def ask_knowledge_base(  # noqa: PLR0913 - mirrors the HTTP surface
        knowledge_base: str,
        question: str,
        workflow: str | None = None,
        mode: str = "hybrid",
        max_results: int = 8,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        session: str | None = None,
        options: dict | None = None,
        source_types: list[str] | None = None,
        exclude_source_types: list[str] | None = None,
        artifact_policy: dict | str | None = None,
        history: list[dict] | None = None,
        depth: str | None = None,
        visual: str | None = None,
        path_prefix: str | None = None,
        exclude_documents: list[str] | None = None,
        current_document: str | None = None,
        current_directory: str | None = None,
        intent: str | None = None,
        source_names: list[str] | None = None,
        artifacts: str | bool | None = None,
        save: bool | None = None,
        model: str | None = None,
        decision_model: str | None = None,
        model_routing: dict | None = None,
        attachments: list[str] | None = None,
        live: str | None = None,
        web: str | bool | None = None,
        reuse: str | None = None,
        knowledge_bases: list[str] | None = None,
        composition_v1: bool = False,
        include_sponsors: bool | None = None,
        as_of: str | None = None,
        ctx: agent_tools.Context = None,
    ) -> dict:
        answer = partial(
            tools.ask_knowledge_base,
            knowledge_base,
            question,
            workflow=workflow,
            mode=mode,
            max_results=max_results,
            source_name=source_name,
            principal=principal,
            principal_groups=principal_groups,
            options=options,
            source_types=source_types,
            exclude_source_types=exclude_source_types,
            artifact_policy=artifact_policy,
            history=history,
            depth=depth,
            visual=visual,
            path_prefix=path_prefix,
            exclude_documents=exclude_documents,
            current_document=current_document,
            current_directory=current_directory,
            intent=intent,
            source_names=source_names,
            artifacts=artifacts,
            save=save,
            conversation_id=session,
            model=model,
            decision_model=decision_model,
            model_routing=model_routing,
            attachments=attachments,
            live=live,
            web=web,
            reuse=reuse,
            knowledge_bases=knowledge_bases,
            composition_v1=composition_v1,
            include_sponsors=include_sponsors,
            as_of=as_of,
            on_passages=agent_tools.telling(ctx),
        )
        return agent_tools.with_questions(
            ctx,
            answer,
            lambda found, said: tools.agents(
                knowledge_base, "reply", question_id=found, answer=said
            ),
            agent_tools.in_answer,
        )

    mcp.tool(meta=app_meta(), description=TOOLS["ask_knowledge_base"])(
        anticipated(ask_knowledge_base)
    )

    @mcp.tool(meta=app_meta(), description=TOOLS["create_visual"])
    @anticipated
    def create_visual(
        knowledge_base: str,
        request: str,
        node_ids: list[str] | None = None,
        kind: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        source_name: str | None = None,
    ) -> dict:
        return tools.create_visual(
            knowledge_base,
            request,
            node_ids=node_ids,
            kind=kind,
            principal=principal,
            principal_groups=principal_groups,
            source_name=source_name,
        )

    @mcp.tool(description=TOOLS["assess_evidence"])
    @anticipated
    def assess_evidence(
        knowledge_base: str,
        question: str,
        passages: list[dict],
        intent: str | None = None,
        answer: str | None = None,
        relevance: bool = True,
    ) -> dict:
        return tools.assess_evidence(
            knowledge_base,
            question,
            passages,
            intent=intent,
            answer=answer,
            relevance=relevance,
        )

    @mcp.tool(meta=app_meta(), description=TOOLS["get_image"])
    @anticipated
    def get_image(
        knowledge_base: str,
        node_id: str,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        still: str | None = None,
    ):
        return image_result(
            tools.get_image(
                knowledge_base,
                node_id,
                principal=principal,
                principal_groups=principal_groups,
                still=still,
            )
        )

    @mcp.resource(
        "pheasant://knowledge-bases/{kb_id}/media/{node_id}",
        description=RESOURCES["media_resource"],
    )
    @anticipated_resource
    def media_resource(kb_id: str, node_id: str) -> bytes:
        found = tools.get_image(kb_id, node_id)
        return base64.b64decode(found["data"])
