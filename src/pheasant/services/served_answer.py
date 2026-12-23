from __future__ import annotations

import copy
import time
from typing import Any

from pheasant.services import ServiceContext
from pheasant.services.errors import AssistantDeadline, ServedQueryOnly
from pheasant.services.served import ServedSearcher, Turn, finish_answer


def _closed(config: Any) -> Any:
    found = copy.copy(config)
    found.assistant = copy.copy(config.assistant)
    found.assistant.inventory = copy.copy(config.assistant.inventory)
    found.assistant.inventory.mode = "off"
    return found


def answer(
    context: ServiceContext,
    request: Any,
    turn: Turn,
    *,
    credential: Any,
    env: dict[str, str],
    on_step: Any,
    on_draft: Any,
    permit: Any,
    request_budget: Any,
    started: float,
) -> dict[str, Any]:
    from pheasant.assistant import keywords
    from pheasant.assistant.chat import answer_question
    from pheasant.assistant.conversation import normalize_history
    from pheasant.request_budget import DeadlineExceeded, activate
    from pheasant.services import answer_admission, assistant, models, usage_traces
    from pheasant.telemetry import usage as metering

    name = turn.names[0]
    directives = keywords.read(request.question)
    if directives.inventory or directives.scope or directives.exclude:
        raise ServedQueryOnly(name)
    held = permit or answer_admission.acquire(context, request)
    budget = request_budget or assistant.create_request_budget(context, request)
    channel = metering.enter_channel(metering.current_channel() or request.channel or "api")
    done = False
    try:
        with activate(budget), metering.tally():
            config = _closed(
                models.config_for(context.config, request.model, request.decision_model)
            )
            payload = answer_question(
                request.question,
                search=ServedSearcher(context.searcher, turn),
                knowledge_base=name,
                config=config,
                credential=credential,
                env=env,
                mode=request.mode,
                max_results=request.max_results,
                workflow=request.workflow,
                options=request.options,
                on_step=on_step,
                on_draft=on_draft,
                history=normalize_history(request.history),
                depth=request.depth,
                visual="none",
                request_budget=budget,
                intent=request.intent,
            )
        finish_answer(payload, turn, ())
        payload["knowledge_base"] = name
        payload["models"] = models.chosen(context.config, request.model, request.decision_model)
        payload["runtime_timings"] = budget.timings()
        payload["server_processing_ms"] = (time.perf_counter() - started) * 1000
        usage_traces.annotate_answer(request, payload)
        done = True
        return payload
    except DeadlineExceeded as error:
        raise AssistantDeadline() from error
    finally:
        metering.METER.operation(metering.ANSWER, time.perf_counter() - started, ok=done)
        metering.leave_channel(channel)
        if permit is None:
            held.release()
