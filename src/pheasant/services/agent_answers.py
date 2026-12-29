from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from typing import Any

from pheasant.persistence import agent_records as records
from pheasant.services import ServiceContext, kb_scope
from pheasant.services.errors import ServiceError

ANSWER = "answer"
MOST_DOCUMENTS = 20
Keep = Callable[[dict[str, Any]], dict[str, Any]]


def _session(context: ServiceContext, request: Any) -> dict[str, Any] | None:
    from pheasant.services import agent_gate, agent_sessions

    named = str(getattr(request, "conversation_id", None) or "").strip()
    if not named or agent_gate.current() is not None:
        return None
    held = records.session(context.state, named)
    return held if held and held["principal"] in agent_sessions._names(context) else None


def _place(context: ServiceContext, request: Any) -> str:
    named = getattr(request, "knowledge_base", None)
    try:
        return context.knowledge_base(named)
    except ServiceError:
        return str(named or kb_scope.requested() or context.config.knowledge_base_id)


@contextmanager
def _step(context: ServiceContext, request: Any) -> Iterator[Keep]:
    from pheasant.services import agent_gate, agent_sessions

    held = _session(context, request)
    if held is None:
        yield lambda told: told
        return
    with agent_gate.step(
        context,
        held["id"],
        agent_sessions.person(),
        agent_gate.LOOK,
        ANSWER,
        kb_id=_place(context, request),
    ) as step:

        def keep(told: dict[str, Any]) -> dict[str, Any]:
            cited = [
                f"{one.get('source_id')}/{one.get('relative_path') or one.get('title') or ''}"
                for one in told.get("citations") or ()
            ]
            step.replied = str(told.get("answer") or "")
            step.used = {"documents": list(dict.fromkeys(cited))[:MOST_DOCUMENTS]}
            return told

        yield keep


def recorded(answers: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    @wraps(answers)
    def run(context: ServiceContext, request: Any, **given: Any) -> dict[str, Any]:
        with _step(context, request) as keep:
            return keep(answers(context, request, **given))

    return run
