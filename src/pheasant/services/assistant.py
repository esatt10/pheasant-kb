"""Answering a question, once — and the assistant's retrieval vocabulary.

``answer`` is the operation behind ``POST /assistant/chat``, its streaming
twin, and the MCP ``ask_knowledge_base`` tool. Before it lived here the HTTP
routes and the tool each called ``assistant.chat.answer_question`` directly
and had already drifted: HTTP refused when ``assistant.enabled`` was off and
MCP answered anyway, HTTP forwarded the memory policy and the tool had no way
to, and only HTTP checked for an empty question. Each difference was one line
on whichever surface had its bug report first.

What stays in the adapters is transport: the session key a browser pasted (an
HTTP concern — MCP has no session to hold one), the progress callback the
streaming route feeds into server-sent events, and observation.

``RETRIEVAL_FIELD_HELP`` is one line per retrieval knob, so a UI — or an agent
reading ``describe_retrieval`` — can explain a setting without going and
reading the workflow module's docstring. It lived in `api/app.py`, and
`mcp_server/tools.py` imported it from there; the text is the operation's.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pheasant.assistant.citation_targets import locate_all
from pheasant.assistant.routing import record_visual
from pheasant.connections import environment as connection_environment
from pheasant.services import (
    ServiceContext,
    attachments,
    kb_scope,
    live_sources,
    source_guides,
    usage_traces,
    verification,
    watch_chat,
    web_research,
)
from pheasant.services.answer_admission import (  # noqa: F401 - re-exported for the routes
    AnswerPermit,
    acquire,
    acquire_waiting,
    deep_spend,
)
from pheasant.services.errors import (
    AssistantDeadline,
    AssistantDisabled,
    DecisionsNotConfigured,
    DecisionsUnavailable,
    EmptyQuestion,
    InvalidRequest,
)
from pheasant.services.region_controls import require_budget

logger = logging.getLogger(__name__)


def create_request_budget(context: ServiceContext, request: AnswerRequest):
    """Start the configured answer deadline before transport dispatch work."""
    from pheasant.assistant.routing import classify_depth, classify_visual
    from pheasant.request_budget import RequestBudget

    assistant = getattr(context.config, "assistant", None)
    latency = getattr(assistant, "latency", None)
    requested_depth = request.depth or (request.options or {}).get("depth")
    depth, _, _ = classify_depth(request.question, requested_depth)
    visual_pin = request.visual or (request.options or {}).get("visual")
    visual_route, _, _ = classify_visual(request.question, visual_pin)
    if visual_route != "none":
        depth = "long"
    seconds = getattr(latency, f"{depth}_deadline_seconds", None)
    return RequestBudget(seconds)


@dataclass(frozen=True)
class AnswerRequest:
    """One question, in the vocabulary both surfaces already speak."""

    question: str
    knowledge_base: str | None = None
    mode: str = "hybrid"
    max_results: int | None = None
    source_name: str | None = None
    source_types: list[str] | None = None
    exclude_source_types: list[str] | None = None
    principal: str | None = None
    principal_groups: list[str] | None = None
    workflow: str | None = None
    options: dict[str, Any] | None = None
    memory: Any = None
    artifact_policy: Any = None
    #: ``include`` (default) / ``exclude`` / ``only``: whether saved
    #: artifacts are evidence for this answer (`services.artifacts.scope`).
    artifacts: Any = None
    #: Keep this answer as an artifact (``True``), don't (``False``), or
    #: follow the region's ``auto_save`` (``None``). Composed answers only.
    save: bool | None = None
    #: The conversation it belongs to, and the surface it came from: what an
    #: artifact kept from it is filed and traced under.
    conversation_id: str | None = None
    channel: str | None = None
    #: Earlier turns of this conversation, oldest first, as the caller holds
    #: them. The region keeps no conversation state — the MCP transport is
    #: stateless by design and a browser tab is the only thing that knows
    #: which turns belong together — so continuity is something the caller
    #: sends rather than something the server remembers.
    history: list[dict[str, Any]] = field(default_factory=list)
    #: ``short`` / ``medium`` / ``long``, or ``None``/``"auto"`` to read it off
    #: the question. See ``assistant.routing``.
    depth: str | None = None
    #: ``none`` / ``auto`` / ``diagram`` — whether a grounded visual rides
    #: along with the answer. ``None`` reads it off the question.
    visual: str | None = None
    #: One file, or everything under one folder, of ``source_name``: every
    #: retrieval this answer runs stays inside it (the taxonomy view's
    #: "search only here").
    path_prefix: str | None = None
    #: Documents to leave out, by name, path or id (`services.scope`); in a
    #: question an unresolvable one is said in a note rather than refused.
    exclude_documents: list[str] | None = None
    #: What the caller has open, which ``@current`` and ``@dir`` are read
    #: against: a document as ``source/path`` or an artifact id, and a folder
    #: as ``source/path`` (``source`` alone for its root).
    current_document: str | None = None
    current_directory: str | None = None
    #: Several sources at once (the sources rail's multi-select). One name
    #: means exactly what ``source_name`` means.
    source_names: list[str] | None = None
    #: The answer shape, pinned: ``knowledge``, ``procedural`` or ``compose``
    #: (``@compose`` in a question says the same). ``None``/``auto`` reads it
    #: off the question.
    intent: str | None = None
    #: The answering and judgement model, by catalog id (`services.models`,
    #: ``GET /models``). ``None`` is the region's default of each.
    model: str | None = None
    decision_model: str | None = None
    #: Ephemeral automatic selection policy; unset follows the saved region default.
    model_routing: dict[str, Any] | None = None
    #: Receipt ids of files the asker just added (`services.attachments`):
    #: read now, before they are indexed, and confirmed once they are.
    attachments: list[str] | None = None
    #: ``include`` / ``exclude`` / ``only`` live sources (`services.live_sources`).
    live: str | None = None
    #: ``off`` / ``fallback`` / ``always``, or ``None`` for the region's web research.
    web: str | None = None
    #: ``off`` asks anew; ``auto``/``None`` lets a repeat be served (`answer_reuse`).
    reuse: str | None = None


def _direct_search(context: ServiceContext, request: AnswerRequest) -> bool:
    from pheasant.assistant import keywords

    settings = getattr(context.config, "assistant", None)
    return getattr(settings, "keywords", True) is not False and bool(
        keywords.read(request.question or "").search
    )


def admit(context: ServiceContext, request: AnswerRequest) -> None:
    """Refuse a question this region will not answer, before any work starts.

    Public because the streaming route must refuse with a status code before it
    opens an event stream; after that, a refusal can only be an event.
    """

    from pheasant.security.authorization import require_permission

    require_permission("knowledge.use")
    from pheasant.services import models as model_catalog

    # An Admin's default models, laid over the catalog for this request.
    context = model_catalog.effective(context)
    direct_search = _direct_search(context, request)
    if request.save is True and not direct_search:
        require_permission("artifacts.manage")
    context.knowledge_base(request.knowledge_base)
    settings = getattr(context.config, "assistant", None)
    if settings is not None and not getattr(settings, "enabled", True):
        raise AssistantDisabled()
    if not (request.question or "").strip():
        raise EmptyQuestion()
    require_budget()  # at the month's spend limit, before any model is called
    from pheasant.assistant.conversation import HistoryError, normalize_history

    if not direct_search:
        try:
            normalize_history(request.history)
        except HistoryError as exc:
            raise InvalidRequest(str(exc)) from exc
    from pheasant.assistant import chat
    from pheasant.services import artifacts

    # A malformed artifacts toggle is refused before a stream opens.
    artifacts.scope(request.artifacts, request.source_name, request.source_names, None)
    from pheasant.services import models

    # An unknown model is refused here, before a stream opens.
    if not direct_search:
        models.resolve(context.config, request.model, request.decision_model)
    from pheasant.services import model_routing

    if not direct_search:
        model_routing.admit(context, request.model_routing, request.model)
    # A receipt the asker may not read is refused before a stream opens.
    if not direct_search:
        attachments.resolve(context, request.attachments, request.knowledge_base)
    if not direct_search:
        web_research.request_mode(request.web)  # validate before a stream opens
    if (
        not direct_search
        and request.intent
        and str(request.intent).strip().lower() not in {"auto", *chat.INTENTS}
    ):
        raise InvalidRequest(
            f"intent must be one of auto, {', '.join(chat.INTENTS)}; got {request.intent!r}"
        )


@kb_scope.binds_request
def answer(
    context: ServiceContext,
    request: AnswerRequest,
    *,
    credential: Any = None,
    env: dict[str, str] | None = None,
    on_step: Callable[[Any], None] | None = None,
    on_draft: Callable[[str], None] | None = None,
    defer_visual: bool = False,
    permit: AnswerPermit | None = None,
    request_budget: Any = None,
) -> dict[str, Any]:
    """A grounded answer with citations, facts, the route taken and any visual.

    ``credential`` is a key a browser session supplied and ``on_step`` a
    progress sink; both are transport-held, which is why they are keyword
    arguments rather than request fields. ``defer_visual`` returns the answer
    with ``visual.status == "pending"`` so a streaming caller can send the text
    first and finish with :func:`render_visual`.
    """

    server_started = time.perf_counter()
    from dataclasses import replace

    from pheasant.security.authorization import scoped_principal
    from pheasant.services import models as model_catalog

    # An Admin's default models, laid over the catalog for this request.
    context = model_catalog.effective(context)
    direct_search = _direct_search(context, request)

    principal, groups = scoped_principal(request.principal, request.principal_groups)
    request = replace(request, principal=principal, principal_groups=groups)
    admission_started = server_started
    admit(context, request)
    from pheasant.assistant.chat import answer_question
    from pheasant.assistant.conversation import normalize_history

    owns_permit = permit is None
    owned_permit = permit or acquire(context, request)
    admission_ms = (time.perf_counter() - admission_started) * 1000
    from pheasant.request_budget import activate

    budget = request_budget or create_request_budget(context, request)
    from pheasant.services import answer_extras, artifacts, chat_commands, kb_scope

    # Only the sources this knowledge base owns, its own saved work among them.
    kb_id, named = context.knowledge_base(request.knowledge_base), request.source_names
    named = artifacts.scope_in(context, kb_id, request.artifacts, request.source_name, named)
    source_name, source_names, exclude_sources = kb_scope.scope(
        context.state, kb_id, context.config.knowledge_base_id, *named
    )
    from pheasant.services import models
    from pheasant.telemetry import usage as metering

    answered = False
    # The channel is set where the call's ledger row was opened
    # (`interactions.observe`), so this agrees with it by construction; a
    # caller with no row (the CLI, a test) names its own surface here.
    ambient = metering.current_channel()
    if ambient and request.channel and ambient != request.channel:
        logger.debug(
            "answer metered as %s, not %s: the row's surface wins", ambient, request.channel
        )
    surface = metering.enter_channel(ambient or request.channel or "api")
    try:
        from pheasant.search.vector_store import collect_query_embedding_metrics

        budget.check()
        from pheasant.telemetry import answer_spend

        research_spend = deep_spend(context, request)
        with (
            activate(budget),
            answer_spend.scope(research_spend),
            collect_query_embedding_metrics() as embedding_metrics,
            metering.tally() as cost,
        ):
            from pheasant.services import model_routing

            answer_env = env if env is not None else connection_environment()
            selected_model, routing_trace = (
                (None, None)
                if direct_search
                else model_routing.select(
                    context, request, env=answer_env, credential=credential, budget=budget
                )
            )
            # A request-local config view carries the selection to every workflow.
            config = (
                context.config
                if direct_search
                else models.config_for(context.config, selected_model, request.decision_model)
            )
            # A routed answer reuses a session key only on its own wire; an answer
            # that needed no choice (``not_needed``) keeps the caller's as it was.
            routed = routing_trace is not None and routing_trace.get("selected") is not None
            if routed:
                answer_env = model_routing.credential_environment(config, credential, answer_env)
            asked, watching = (
                (request.question, None)
                if direct_search
                else watch_chat.watch_keyword(context, request)
            )
            attached = (
                None
                if direct_search
                else attachments.reader(context, request.attachments, request.knowledge_base)
            )
            live = None
            if not direct_search:
                asked, source_name, source_names, live = live_sources.for_answer(
                    context, kb_id, request, asked, source_name, source_names, exclude_sources
                )
            scope = (source_name, source_names, exclude_sources)
            if direct_search:
                from pheasant.services.answer_reuse import Probe

                probe = Probe(asked=asked)
            else:
                probe = answer_extras.begin(
                    context, request, kb_id, asked, scope, live, selected_model
                )
            asked = probe.asked
            payload = probe.hit or answer_question(
                asked,
                search=context.searcher,
                knowledge_base=context.knowledge_base(request.knowledge_base),
                config=config,
                graph=context.graph,
                state=context.state,
                credential=None if routed else credential,
                env=answer_env,
                mode=request.mode,
                max_results=request.max_results,
                source_name=source_name,
                principal=request.principal,
                principal_groups=request.principal_groups,
                workflow=request.workflow,
                options=request.options,
                on_step=on_step,
                on_draft=on_draft,
                memory=request.artifact_policy
                if request.artifact_policy is not None
                else request.memory,
                source_types=request.source_types,
                exclude_source_types=request.exclude_source_types,
                history=[] if direct_search else normalize_history(request.history),
                depth=request.depth,
                visual=request.visual,
                defer_visual=defer_visual,
                request_budget=budget,
                path_prefix=request.path_prefix,
                exclude_documents=request.exclude_documents,
                current_document=request.current_document,
                current_directory=request.current_directory,
                remove_documents=chat_commands.remover(context, request),
                run_command=chat_commands.commander(context, request),
                unwatch=watch_chat.unwatcher(context, request),
                web_switch=web_research.switcher(context, request),
                source_names=source_names,
                exclude_sources=exclude_sources,
                intent=request.intent,
                attachments=attached or None,
                live=live,
            )
            live_sources.report(payload, live)
            attachments.outcome(attached, payload)
            from pheasant.assistant.citation_targets import locate_all

            # After the answer exists: names where each citation can be opened.
            locate_all(payload)
            # Web research where the knowledge base could not answer, or @web.
            if not direct_search:
                web_research.augment(
                    context, request, payload, config, answer_env, credential, on_step, routed, live
                )
                answer_extras.after(
                    context,
                    request,
                    probe,
                    payload,
                    config,
                    answer_env,
                    credential,
                    routed,
                    on_step,
                )
            payload["suggestions"] = (
                []
                if direct_search
                else source_guides.next_questions(
                    context,
                    context.knowledge_base(request.knowledge_base),
                    asked,
                    payload.get("citations") or [],
                )
            )
            payload["query_embedding"] = embedding_metrics.as_dict()
            payload["models"] = (
                {"chat": None, "decision": None}
                if direct_search
                else models.chosen(context.config, selected_model, request.decision_model)
            )
            if routing_trace is not None:
                payload["model_routing"] = routing_trace
            # A watched question someone vouched for says so (never gates access).
            if (
                not direct_search
                and (vouched := verification.for_question(context, asked)) is not None
            ):
                payload["verification"] = vouched
            # A composed answer is kept as an artifact the moment it exists,
            # for every surface: `services/artifacts.py`.
            kept = artifacts.keep_composed(
                context,
                request.question,
                request.principal,
                payload,
                save=request.save,
                conversation_id=request.conversation_id,
                channel=request.channel,
            )
            if kept is not None:
                payload["artifact"] = kept
            if watching is not None:
                payload["watch"] = watch_chat.keep_watched(context, request, watching, payload)
            if research_spend is not None:
                route = payload.get("route") or {}
                if route.get("research") == "deep":
                    payload["research"] = {"mode": "deep", "spend": research_spend.summary()}
            payload["admission_ms"] = admission_ms
            payload["runtime_timings"] = budget.timings()
            payload["server_processing_ms"] = (time.perf_counter() - server_started) * 1000
            answer_extras.finish(context, kb_id, probe, payload, cost, retain=not direct_search)
            # Its models, route and steps onto the ledger row: the usage drill-down.
            usage_traces.annotate_answer(request, payload)
            answered = True
            return payload
    except Exception as exc:
        from pheasant.request_budget import DeadlineExceeded

        if isinstance(exc, DeadlineExceeded):
            raise AssistantDeadline() from exc
        raise
    finally:
        metering.METER.operation(metering.ANSWER, time.perf_counter() - server_started, ok=answered)
        metering.leave_channel(surface)
        if owns_permit:
            owned_permit.release()


#: Passages one visual may be drawn from. A diagram of thirty sources is a
#: diagram of nothing in particular.
MAX_VISUAL_PASSAGES = 12


@dataclass(frozen=True)
class VisualRequest:
    """Draw ``request`` from named passages, or from what a search finds for it."""

    request: str
    node_ids: list[str] = field(default_factory=list)
    kind: str | None = None
    knowledge_base: str | None = None
    principal: str | None = None
    principal_groups: list[str] | None = None
    source_name: str | None = None
    max_passages: int = 8
    conversation_id: str | None = None  # the UI's, so the trace joins its session


def visualize(
    context: ServiceContext,
    request: VisualRequest,
    *,
    credential: Any = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """A grounded visual on demand — "visualize this passage", or "draw X".

    With ``node_ids`` the visual is drawn from exactly those passages (a
    chunk id or an artifact id each, read-checked one by one); without, from
    what an ordinary search for ``request`` returns, under the same criteria,
    ACL and memory policy as ``search``. ``kind="image"`` shows the images
    those passages hold instead of drawing one.
    """

    kb_id = context.knowledge_base(request.knowledge_base)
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
        citations = _named_citations(context, request)
    else:
        from pheasant.services import retrieval as retrieval_service

        found = retrieval_service.search(
            context,
            retrieval_service.SearchRequest(
                query=text,
                knowledge_base=kb_id,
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
    with usage_traces.visual_trace(request) as trace:  # the drill-down's row for it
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


def _owning_artifact(context: ServiceContext, node_id: str) -> tuple[str, str | None]:
    """The artifact a named node belongs to, and its heading path if it is a heading.

    A visual's own evidence -- what its "Redraw as" sends back -- includes the
    graph arm's hits, so a heading or a symbol is named as often as a chunk.
    Refusing them refused every redraw of an answer that had one. They are
    read under the file that owns them, the rule ``acl_subject`` already
    applies to search results; a node that resolves to no file is returned as
    itself, which the caller then refuses as before.
    """

    from pheasant.security.acl import acl_subject

    try:
        attrs = context.graph.nodes.get(node_id) if context.graph is not None else None
    except Exception:  # noqa: BLE001 - an unreachable graph names no owner
        attrs = None
    if not attrs:
        return node_id, None
    node = dict(attrs)
    owner = acl_subject(node_id, node.get("type"), node.get("artifact_id"))
    heading_path = node.get("heading_path") if node.get("type") == "heading" else None
    return owner, (str(heading_path) if heading_path else None)


def _named_citations(context: ServiceContext, request: VisualRequest) -> list[dict[str, Any]]:
    """Citation records for the passages a caller named, in the order named."""

    from pheasant.services.errors import NodeNotFound
    from pheasant.services.graph import require_readable

    citations: list[dict[str, Any]] = []
    seen: set[str] = set()
    for node_id in request.node_ids:
        node_id = str(node_id)
        chunk = context.state.rows(
            "SELECT id, artifact_id, text, heading_path FROM chunks WHERE id=? LIMIT 1", (node_id,)
        )
        artifact_id = str(chunk[0]["artifact_id"]) if chunk else node_id
        heading_path = None
        if not chunk:
            artifact_id, heading_path = _owning_artifact(context, node_id)
        artifact = context.state.rows(
            "SELECT id, relative_path, source_id, type FROM artifacts WHERE id=? LIMIT 1",
            (artifact_id,),
        )
        if not artifact:
            raise NodeNotFound(node_id)
        require_readable(context, artifact_id, request.principal, request.principal_groups)
        if node_id in seen:
            continue
        seen.add(node_id)
        if chunk:
            text = str(chunk[0]["text"] or "")
        else:
            rows = (
                context.state.rows(
                    "SELECT text FROM chunks WHERE artifact_id=? AND heading_path=? "
                    "ORDER BY chunk_index LIMIT 4",
                    (artifact_id, heading_path),
                )
                if heading_path
                else []
            ) or context.state.rows(
                "SELECT text FROM chunks WHERE artifact_id=? ORDER BY chunk_index LIMIT 4",
                (artifact_id,),
            )
            text = "\n\n".join(str(row["text"] or "") for row in rows)
        row = dict(artifact[0])
        citations.append(
            {
                "index": len(citations) + 1,
                "node_id": artifact_id,
                "chunk_id": node_id if chunk else None,
                "title": row.get("relative_path") or artifact_id,
                "relative_path": row.get("relative_path"),
                "source_id": row.get("source_id"),
                "type": row.get("type"),
                "snippet": text[:1500],
                **(
                    {"heading_path": chunk[0]["heading_path"]}
                    if chunk and chunk[0]["heading_path"]
                    else {}
                ),
                "used": False,
            }
        )
    return citations


def render_visual(
    context: ServiceContext,
    payload: dict[str, Any],
    *,
    credential: Any = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Finish a deferred visual from the answer payload it belongs to.

    Built from the payload alone — its citations, facts and figures — so the
    picture is drawn from exactly the evidence the answer was written from.
    """

    from pheasant.assistant.answering import attach_visual, resolve_llm, visual_documents
    from pheasant.services import models

    # Drawn by the model that wrote the answer it belongs to.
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


#: One line per retrieval knob, so a UI (or an agent reading
#: ``describe_retrieval``) can explain a setting without the caller having to
#: go and read the workflow module's docstring.
RETRIEVAL_FIELD_HELP: dict[str, str] = {
    "max_rounds": "plan → retrieve → grade turns before answering with what is in "
    "hand. 1 disables the re-plan loop.",
    "per_query_results": "passages fetched per query per search mode.",
    "max_context_passages": "total passages offered to the answering step.",
    "retrieval_modes": "search modes to fan out over (text, vector, graph, hybrid). "
    "'vector' is dropped automatically when no vector index is built.",
    "expand_graph": "walk the knowledge graph out of the best hits, reaching "
    "documents that share no vocabulary with the question.",
    "expand_depth": "hops to walk when expanding.",
    "expand_per_node": "neighbours taken per expanded node.",
    "grade_evidence": "ask the model to grade its own evidence before answering.",
    "grader_model": "optional model for evidence sufficiency checks when separate grading is "
    "enabled; combined grade-and-answer uses the assistant model for both.",
    "planner_reasoning_effort": "optional Luna reasoning effort for query planning; unset "
    "preserves the provider default.",
    "grader_reasoning_effort": "optional Luna reasoning effort for evidence grading; unset "
    "preserves the provider default.",
    "verify_citations": "drop [n] markers that do not resolve to a real citation.",
    "max_facts": "graph facts surfaced alongside the answer.",
}


#: How many passages one ``assess_evidence`` call judges, and how much of each.
MAX_ASSESS_PASSAGES = 24
ASSESS_PASSAGE_CHARS = 4000


@dataclass
class AssessRequest:
    """Judge a caller's own evidence (and optionally its answer) for a question."""

    question: str
    #: ``[{"text": ..., "title": ...}]`` — typically ``search_context`` hits the
    #: caller already holds. Their text is judged as sent; nothing is read
    #: from the index, so there is no ACL to apply and none to bypass.
    passages: list[Any]
    knowledge_base: str | None = None
    #: ``knowledge`` or ``procedural``; unset reads it off the question.
    intent: str | None = None
    answer: str | None = None
    relevance: bool = True


def assess_evidence(
    context: ServiceContext, request: AssessRequest, *, env: dict[str, str] | None = None
) -> dict[str, Any]:
    """Is this evidence enough to answer the question — and is this answer supported?

    The same typed judgements the agentic workflow's gates ask
    (``assistant.workflows.decision_gates``), at the same thresholds, over
    passages the caller supplies: for an agent doing its own retrieval with
    ``search_context`` that wants the region's "is this enough?" without
    handing the question over. A probability per judgement, the threshold it
    was read against, and the verdict.
    """

    from pheasant.assistant import chat, decisions
    from pheasant.assistant.answering import resolve_llm
    from pheasant.assistant.workflows import decision_gates as gates

    kb_id = context.knowledge_base(request.knowledge_base)
    settings = getattr(context.config, "assistant", None)
    if settings is not None and not getattr(settings, "enabled", True):
        raise AssistantDisabled()
    question = (request.question or "").strip()
    if not question:
        raise EmptyQuestion()
    require_budget()
    if not isinstance(request.passages, list) or not request.passages:
        raise InvalidRequest("passages must be a non-empty list of {text, title}")
    if len(request.passages) > MAX_ASSESS_PASSAGES:
        raise InvalidRequest(
            f"at most {MAX_ASSESS_PASSAGES} passages are judged at once; "
            f"this request sends {len(request.passages)}"
        )
    items: list[tuple[str, str]] = []
    for index, passage in enumerate(request.passages, start=1):
        text = passage.get("text") if isinstance(passage, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise InvalidRequest(f"passage {index} has no text")
        title = passage.get("title") or passage.get("relative_path") or f"passage {index}"
        items.append((str(title), text[:ASSESS_PASSAGE_CHARS]))
    intent = str(request.intent or "").strip().lower()
    if intent not in chat.INTENTS:
        intent = chat.classify_intent(question)[0]

    env = env if env is not None else connection_environment()
    decider = decisions.resolve_decider(settings, resolve_llm(context.config, None, env), env)
    if decider is None:
        raise DecisionsNotConfigured()
    shown = [gates.Shown(title=title, snippet=text) for title, text in items]
    questions = [
        decisions.predicate("sufficient", gates.sufficiency_question(intent)),
        decisions.choice(
            "miss",
            "What, if anything, is the main gap between the passages and what the question needs?",
            list(gates.MISS_KINDS.items()),
        ),
    ]
    if request.relevance:
        questions += gates._relevance_questions(len(shown))
    answer_text = (request.answer or "").strip()
    try:
        judged = decider.decide(
            gates.evidence_input(question, intent, shown, {}, chars=ASSESS_PASSAGE_CHARS),
            questions,
        )
        accepted = None
        if answer_text:
            lines = [f"QUESTION: {question}", "", "ANSWER:", answer_text, "", "PASSAGES:"]
            for index, (title, text) in enumerate(items, start=1):
                lines += [f"[{index}] {title}", text, ""]
            accepted = decider.decide(
                "\n".join(lines),
                [
                    decisions.predicate("grounded", gates.GROUNDED),
                    decisions.predicate("responsive", gates.RESPONSIVE),
                ],
            )
    except decisions.DecisionUnavailable as exc:
        decisions.record("assess", "unavailable")
        if decider.unavailable_reason:
            raise DecisionsNotConfigured(decider.unavailable_reason) from exc
        raise DecisionsUnavailable(exc) from exc
    probability = judged.probability("sufficient")
    if probability is None:
        decisions.record("assess", "unavailable")
        raise DecisionsUnavailable("the sufficiency question was refused")
    sufficient = probability >= decider.sufficient_threshold
    decisions.record("assess", "sufficient" if sufficient else "insufficient", judged.seconds)
    miss = judged.choice("miss")
    kind = gates.miss_of(miss, sufficient)
    result: dict[str, Any] = {
        "knowledge_base": kb_id,
        "model": decider.model,
        "intent": intent,
        "sufficient": {
            "verdict": sufficient,
            "probability": probability,
            "threshold": decider.sufficient_threshold,
        },
        "missing": {
            "kind": None if sufficient else kind,
            "description": None if sufficient else gates.miss_description(kind),
            "probabilities": miss.probabilities if miss else {},
        },
    }
    if request.relevance:
        result["passages"] = [
            {
                "index": index,
                "probability": judged.probability(f"relevant_{index}"),
                "relevant": (judged.probability(f"relevant_{index}") or 0.0)
                >= decider.relevant_threshold,
            }
            for index in range(1, len(shown) + 1)
        ]
    if accepted is not None:
        grounded, responsive = accepted.probability("grounded"), accepted.probability("responsive")
        result["answer"] = {
            "accepted": None
            if grounded is None or responsive is None
            else grounded >= decider.accept_threshold and responsive >= decider.accept_threshold,
            "grounded": grounded,
            "responsive": responsive,
            "threshold": decider.accept_threshold,
        }
    return result
