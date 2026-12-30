from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pheasant.assistant import attribution
from pheasant.assistant.citation_targets import locate_all
from pheasant.assistant.routing import record_visual
from pheasant.connections import environment as connection_environment
from pheasant.extensions import annotate_hits
from pheasant.search.media_hits import asked_for
from pheasant.services import (
    ServiceContext,
    agent_answers,
    attachments,
    document_uses,
    kb_scope,
    live_sources,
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
from pheasant.services.visual_citations import _named_citations

logger = logging.getLogger(__name__)


def create_request_budget(context: ServiceContext, request: AnswerRequest):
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
    artifacts: Any = None
    save: bool | None = None
    conversation_id: str | None = None
    channel: str | None = None
    history: list[dict[str, Any]] = field(default_factory=list)
    depth: str | None = None
    visual: str | None = None
    path_prefix: str | None = None
    exclude_documents: list[str] | None = None
    current_document: str | None = None
    current_directory: str | None = None
    source_names: list[str] | None = None
    intent: str | None = None
    model: str | None = None
    decision_model: str | None = None
    model_routing: dict[str, Any] | None = None
    attachments: list[str] | None = None
    live: str | None = None
    web: str | None = None
    reuse: str | None = None
    knowledge_bases: list[str] | None = None
    composition_v1: bool = False
    include_sponsors: bool | None = None
    complete_search: bool = False
    as_of: str | None = None
    filters: dict[str, Any] | None = None
    answer_id: str | None = None


def _direct_search(context: ServiceContext, request: AnswerRequest) -> bool:
    from pheasant.assistant import keywords

    settings = getattr(context.config, "assistant", None)
    return getattr(settings, "keywords", True) is not False and bool(
        keywords.read(request.question or "").search
    )


def admit(context: ServiceContext, request: AnswerRequest) -> None:
    from pheasant.security.authorization import require_permission

    require_permission("knowledge.use")
    from pheasant.services import models as model_catalog

    context = model_catalog.effective(context)
    direct_search = _direct_search(context, request)
    if request.save is True and not direct_search:
        require_permission("artifacts.manage")
    from pheasant.services import fluid_cut, served, session_settings

    union = None
    request, only_served = served.own_part(context, request)
    if only_served:
        pass
    elif request.knowledge_bases or fluid_cut.involves_virtual(
        context, request.knowledge_base, None
    ):
        union = fluid_cut.union_for(
            context, request.knowledge_base, request.knowledge_bases, request.composition_v1
        )
        if request.save is True and not union.native and len(union.cuts) != 1:
            from pheasant.services.errors import ReadOnlyComposition

            raise ReadOnlyComposition(union.names[0] if union.names else "composition")
    else:
        context.knowledge_base(request.knowledge_base)
    settings = getattr(context.config, "assistant", None)
    if settings is not None and not getattr(settings, "enabled", True):
        raise AssistantDisabled()
    if not (request.question or "").strip():
        raise EmptyQuestion()
    require_budget()
    from pheasant.assistant.conversation import HistoryError, normalize_history

    if not direct_search:
        try:
            normalize_history(request.history)
        except HistoryError as exc:
            raise InvalidRequest(str(exc)) from exc
    from pheasant.assistant import chat
    from pheasant.services import artifacts

    artifacts.scope(request.artifacts, request.source_name, request.source_names, None)
    from pheasant.services import models

    if not direct_search:
        models.resolve(context.config, request.model, request.decision_model)
    from pheasant.services import model_routing

    if not direct_search:
        model_routing.admit(context, request.model_routing, request.model)
    if not direct_search:
        attachments.resolve(context, request.attachments, request.knowledge_base)
    if not direct_search:
        web_research.request_mode(request.web)
        session_settings.hold(context, request)
    if (
        not direct_search
        and request.intent
        and str(request.intent).strip().lower() not in {"auto", *chat.INTENTS}
    ):
        raise InvalidRequest(
            f"intent must be one of auto, {', '.join(chat.INTENTS)}; got {request.intent!r}"
        )


@agent_answers.recorded
@asked_for
def answer(
    context: ServiceContext, request: AnswerRequest, *, credential: Any = None, **given: Any
) -> dict[str, Any]:
    from pheasant.services import models, served, served_answer, session_settings

    started = time.perf_counter()
    if not _direct_search(context, request):
        request = session_settings.hold(context, request)
    if served.any_links(context):
        admit(context, request)
    turn, asked = served.begin_answer(context, request)
    if turn is None or not turn.alone:
        return _answer_own(context, asked, credential=credential, turn=turn, **given)
    env = given.get("env")
    return served_answer.answer(
        models.effective(context),
        asked,
        turn,
        credential=credential,
        env=env if env is not None else connection_environment(),
        on_step=given.get("on_step"),
        on_draft=given.get("on_draft"),
        permit=given.get("permit"),
        request_budget=given.get("request_budget"),
        started=started,
    )


@kb_scope.binds_request
def _answer_own(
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
    turn: Any = None,
) -> dict[str, Any]:
    server_started = time.perf_counter()
    from pheasant.services import models as model_catalog

    context = model_catalog.effective(context)
    from pheasant.services import history

    request, past = history.open_answer(context, request)
    try:
        return _answer(
            context,
            request,
            past,
            server_started,
            credential=credential,
            env=env,
            on_step=on_step,
            on_draft=on_draft,
            defer_visual=defer_visual,
            permit=permit,
            request_budget=request_budget,
            turn=turn,
        )
    finally:
        past.close()


def _answer(
    context: ServiceContext,
    request: AnswerRequest,
    past: Any,
    server_started: float,
    *,
    credential: Any,
    env: dict[str, str] | None,
    on_step: Callable[[Any], None] | None,
    on_draft: Callable[[str], None] | None,
    defer_visual: bool,
    permit: AnswerPermit | None,
    request_budget: Any,
    turn: Any = None,
) -> dict[str, Any]:
    from dataclasses import replace

    from pheasant.security.authorization import scoped_principal
    from pheasant.services import chat_commands, history

    request = chat_commands.redirected(context, request)
    direct_search = _direct_search(context, request)
    principal, groups = scoped_principal(request.principal, request.principal_groups)
    request = replace(request, principal=principal, principal_groups=groups)
    admission_started = server_started
    admit(context, request)
    attached = (
        None
        if direct_search
        else attachments.reader(context, request.attachments, request.knowledge_base)
    )
    from pheasant.assistant.chat import answer_question
    from pheasant.assistant.conversation import normalize_history

    owns_permit = permit is None
    owned_permit = permit or acquire(context, request)
    admission_ms = (time.perf_counter() - admission_started) * 1000
    from pheasant.request_budget import activate

    budget = request_budget or create_request_budget(context, request)
    from pheasant.services import (
        answer_extras,
        artifacts,
        composed_storage,
        fluid_cut,
        served,
    )

    union, kb_id, source_name, source_names, exclude_sources = fluid_cut.prepare_answer(
        context, request
    )
    from pheasant.services import models
    from pheasant.telemetry import usage as metering

    answered = False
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
            config = (
                context.config
                if direct_search
                else models.config_for(context.config, selected_model, request.decision_model)
            )
            routed = routing_trace is not None and routing_trace.get("selected") is not None
            if routed:
                answer_env = model_routing.credential_environment(config, credential, answer_env)
            asked, watching = (
                (request.question, None)
                if direct_search
                else watch_chat.watch_keyword(context, request)
            )
            history.refuse_with(past.instant, a_watch=watching)
            live = None
            if not direct_search:
                asked, source_name, source_names, live = live_sources.for_answer(
                    context, kb_id, request, asked, source_name, source_names, exclude_sources
                )
            scope = (source_name, source_names, exclude_sources)
            if direct_search or union is not None or past.instant is not None or turn is not None:
                from pheasant.services.answer_reuse import Probe

                probe = Probe(asked=asked)
            else:
                probe = answer_extras.begin(
                    context, request, kb_id, asked, scope, live, selected_model
                )
            asked = probe.asked
            search_engine = (
                fluid_cut.CutSearcher(context.searcher, context, union)
                if union is not None
                else context.searcher
            )
            if turn is not None:
                search_engine = served.ServedSearcher(search_engine, turn)
            answer_kb = (
                kb_id if union is not None else context.knowledge_base(request.knowledge_base)
            )
            payload = probe.hit or answer_question(
                asked,
                search=search_engine,
                knowledge_base=answer_kb,
                config=config,
                graph=context.graph if past.instant is None else None,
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
                remove_documents=None if past.instant else chat_commands.remover(context, request),
                run_command=None if past.instant else chat_commands.commander(context, request),
                unwatch=watch_chat.unwatcher(context, request),
                web_switch=web_research.switcher(context, request),
                source_names=source_names,
                exclude_sources=exclude_sources,
                intent=request.intent,
                attachments=attached or None,
                live=live,
                **({"filters": request.filters} if request.filters else {}),
                **({"complete_search": True} if request.complete_search else {}),
            )
            from pheasant.services import coverage, pack_coverage

            if past.instant is None:
                only = [source_name] if source_name else source_names or None
                coverage.attach(context, payload, kb_id, only, exclude_sources or ())
            pack_coverage.attach(
                payload,
                pack_coverage.block(context.state, [kb_id])
                if union is None
                else pack_coverage.for_union(context, union),
            )
            if union is not None:
                fluid_cut.verify_union(context, union)
                payload["workspace_scope"] = union.describe()
            live_sources.report(payload, live)
            if turn is not None:
                served.finish_answer(payload, turn, union.names if union is not None else [kb_id])
            attachments.outcome(attached, payload)
            locate_all(payload)
            attribution.apply(payload)
            annotate_hits(context, payload.get("citations") or [])
            history.annotate(context, payload.get("citations") or [])
            if not direct_search:
                web_research.augment(
                    context, request, payload, config, answer_env, credential, on_step, routed, live
                )
                if past.instant is None:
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
            if past.instant is not None:
                history.cite(context, payload.get("citations") or [], past.instant)
                past.close()
                payload["as_of"] = history.describe(context, past.instant)
            payload["query_embedding"] = embedding_metrics.as_dict()
            payload["models"] = (
                {"chat": None, "decision": None}
                if direct_search
                else models.chosen(context.config, selected_model, request.decision_model)
            )
            if routing_trace is not None:
                payload["model_routing"] = routing_trace
            if (
                not direct_search
                and past.instant is None
                and (vouched := verification.for_question(context, asked)) is not None
            ):
                payload["verification"] = vouched
            with composed_storage.for_answer(context, request, union) as somewhere:
                kept = (
                    artifacts.keep_composed(
                        context,
                        request.question,
                        request.principal,
                        payload,
                        save=request.save,
                        conversation_id=request.conversation_id,
                        channel=request.channel,
                    )
                    if somewhere
                    else None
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
            payload["server_processing_ms"] = (time.perf_counter() - server_started) * 1000
            payload["receipt"]["seconds"] = round(payload["server_processing_ms"] / 1000, 3)
            usage_traces.annotate_answer(request, payload)
            document_uses.answered(
                context, answer_kb, payload, request.answer_id or payload.get("run_id")
            )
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


MAX_ASSESS_PASSAGES = 24
ASSESS_PASSAGE_CHARS = 4000


@dataclass
class AssessRequest:
    question: str
    passages: list[Any]
    knowledge_base: str | None = None
    intent: str | None = None
    answer: str | None = None
    relevance: bool = True


def assess_evidence(
    context: ServiceContext, request: AssessRequest, *, env: dict[str, str] | None = None
) -> dict[str, Any]:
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
            asked = gates.acceptance_questions(decider, answer_text, list(range(1, len(items) + 1)))
            accepted = decider.decide("\n".join(lines), asked)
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
        result["answer"] = gates.acceptance_report(decider, accepted, asked)
    return result
