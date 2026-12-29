from __future__ import annotations

from typing import Any

SPAN = "pheasant.agent.step"
AGENT = "pheasant"
NAMES = {
    "operation": "gen_ai.operation.name",
    "agent": "gen_ai.agent.name",
    "session": "gen_ai.conversation.id",
    "action": "gen_ai.tool.name",
    "step": "gen_ai.tool.call.id",
    "kind": "pheasant.agent.kind",
    "level": "pheasant.agent.level",
    "right": "pheasant.agent.right",
    "trigger": "pheasant.agent.trigger",
    "state": "pheasant.agent.state",
    "approval": "pheasant.agent.approval",
    "knowledge_base": "pheasant.knowledge_base",
    "cost": "pheasant.cost_usd",
}


def ended(started_ns: int, failed: bool, **told: Any) -> None:
    from pheasant.telemetry.interactions import (
        TRACING,
        InteractionContext,
        current_trace,
        current_trace_flags,
    )

    if not TRACING.enabled or TRACING.tracer is None:
        return
    from opentelemetry import trace
    from opentelemetry.trace import Status, StatusCode

    told["agent"] = AGENT
    told["operation"] = "invoke_agent" if told.get("kind") == "ask" else "execute_tool"
    ambient, context = current_trace(), None
    if ambient and not trace.get_current_span().get_span_context().is_valid:
        parent = f"00-{ambient[0]}-{ambient[1]}-{current_trace_flags():02x}"
        context = TRACING.parent_context(InteractionContext.create(traceparent=parent))
    made = TRACING.tracer.start_span(
        SPAN,
        context=context,
        start_time=started_ns,
        attributes={NAMES[name]: value for name, value in told.items() if value is not None},
    )
    if failed:
        made.set_status(Status(StatusCode.ERROR))
    made.end()
