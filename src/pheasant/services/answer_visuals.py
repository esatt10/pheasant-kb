from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from pheasant.assistant.citation_targets import locate_all
from pheasant.assistant.routing import record_visual
from pheasant.services import ServiceContext, usage_traces
from pheasant.services.errors import AssistantDisabled, InvalidRequest
from pheasant.services.visual_citations import _named_citations

logger = logging.getLogger(__name__)

MAX_VISUAL_PASSAGES = 12


@dataclass(frozen=True)
class VisualRequest:
    request: str
    node_ids: list[str] = field(default_factory=list)
    kind: str | None = None
    knowledge_base: str | None = None
    principal: str | None = None
    principal_groups: list[str] | None = None
    source_name: str | None = None
    max_passages: int = 8
    conversation_id: str | None = None


def visualize(
    context: ServiceContext,
    request: VisualRequest,
    *,
    credential: Any = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    from pheasant.services import fluid_cut

    cut = fluid_cut.cut_for(context, request.knowledge_base)
    kb_id = (
        context.config.knowledge_base_id if cut else context.knowledge_base(request.knowledge_base)
    )
    settings = getattr(context.config, "assistant", None)
    if settings is not None and not getattr(settings, "enabled", True):
        raise AssistantDisabled()
    text = (request.request or "").strip()
    if not text:
        raise InvalidRequest("request must say what to draw")
    if len(request.node_ids) > MAX_VISUAL_PASSAGES:
        raise InvalidRequest(
            f"a visual is drawn from at most {MAX_VISUAL_PASSAGES} passages; "
            f"this request names {len(request.node_ids)}"
        )

    from pheasant.assistant import answering, chat
    from pheasant.graph.figures import collect_figures, with_full_captions
    from pheasant.graph.query_service import GraphQueryError

    if request.node_ids:
        citations = _named_citations(context, request, cut)
    else:
        from pheasant.services import retrieval as retrieval_service

        found = retrieval_service.search(
            context,
            retrieval_service.SearchRequest(
                query=text,
                knowledge_base=cut.kb_id if cut else kb_id,
                max_results=max(1, min(int(request.max_passages), MAX_VISUAL_PASSAGES)),
                source_name=request.source_name,
                principal=request.principal,
                principal_groups=request.principal_groups,
            ),
        )
        citations = chat.build_citations(found.get("results") or [], MAX_VISUAL_PASSAGES)
    node_ids = [str(c["node_id"]) for c in citations if c.get("node_id")]
    facts = chat.collect_facts(context.graph, node_ids, 12)
    try:
        found_figures = collect_figures(context.graph, node_ids)
    except GraphQueryError as exc:
        logger.warning("graph figures unavailable; continuing without them: %s", exc)
        found_figures = []
    figures = answering.number_figures(with_full_captions(context.state, found_figures), citations)
    kind = (request.kind or "").strip().lower() or None
    llm = answering.resolve_llm(context.config, credential, env)
    with usage_traces.visual_trace(request) as trace:
        visual = answering.visual_for(
            text,
            "image" if kind == "image" else "diagram",
            citations=citations,
            facts=facts,
            figures=figures,
            llm=llm,
            kind=kind,
            documents=answering.visual_documents(
                citations,
                state=context.state,
                knowledge_base=kb_id,
                graph=context.graph,
                config=context.config,
                question=text,
            )
            if llm is not None
            else None,
        )
    if visual is not None and visual.get("type") == "diagram" and citations:
        visual["redraw"] = answering.redraw_handle(text, citations, kb_id)
    record_visual(visual)
    return trace.finish(
        locate_all(
            {
                "request": text,
                "visual": visual,
                "citations": citations,
                "facts": facts,
                "figures": figures,
            }
        )
    )


def render_visual(
    context: ServiceContext,
    payload: dict[str, Any],
    *,
    credential: Any = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    from pheasant.assistant.answering import attach_visual, resolve_llm, visual_documents
    from pheasant.services import models

    picked = payload.get("models") or {}
    llm = resolve_llm(models.config_for(context.config, picked.get("chat")), credential, env)
    kb_id = context.knowledge_base(payload.get("knowledge_base"))
    return attach_visual(
        payload,
        llm=llm,
        documents=visual_documents(
            payload.get("citations") or [],
            state=context.state,
            knowledge_base=kb_id,
            graph=context.graph,
            config=context.config,
            question=payload.get("search_question") or payload.get("question"),
        )
        if llm is not None
        else None,
        knowledge_base=kb_id,
    )
