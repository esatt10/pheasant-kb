from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from pheasant import cancel_scope
from pheasant.persistence import agent_records as records
from pheasant.security.authorization import require_permission
from pheasant.security.content_guard import without_secrets
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, agent_actions, agent_session
from pheasant.services.errors import RecordUnavailable, ServiceError

logger = logging.getLogger(__name__)
ASK, LOOK, ACTION, UNDO, SETTING = "ask", "look", "action", "undo", "setting"


@dataclass
class Step:
    id: str
    kb_id: str | None = None
    bases: tuple[str, ...] = ()
    result: dict[str, Any] = field(default_factory=dict)
    undo: dict[str, Any] = field(default_factory=dict)
    used: dict[str, Any] = field(default_factory=dict)
    replied: str = ""
    inner: int = 0


_STEP: ContextVar[Step | None] = ContextVar("pheasant_agent_step", default=None)


def current() -> str | None:
    held = _STEP.get()
    return held.id if held is not None else None


def private_owner(context: ServiceContext, kb_id: str | None) -> str | None:
    from pheasant.services import kb_scope, virtual_kbs

    if not kb_id:
        return None
    row = kb_scope.lifecycle_row(context.state, kb_id)
    if row is not None:
        return str(row["owner"] or "") if row.get("visibility") == "private" else None
    virtual = virtual_kbs.find(context, kb_id)
    if virtual is None:
        return None
    identity = current_identity()
    return str(virtual.get("owner") or (identity.principal if identity else ""))


@contextmanager
def step(
    context: ServiceContext,
    session: str,
    who: str,
    kind: str,
    action: str,
    *,
    needs: str = "knowledge.use",
    level: int = 1,
    kb_id: str | None = None,
    inputs: dict[str, Any] | None = None,
    approval: dict[str, Any] | None = None,
    said: str = "",
    trigger: str = "asked",
) -> Iterator[Step]:
    from pheasant.telemetry.interactions import current_trace
    from pheasant.telemetry.usage import tally

    cancel_scope.check()
    require_permission(needs)
    trace = current_trace() or (None, None)
    values = {
        "session_id": session,
        "principal": who,
        "kb_id": kb_id,
        "private_owner": private_owner(context, kb_id),
        "kind": kind,
        "action": action,
        "level": level,
        "needs": needs,
        "trigger": trigger,
        "inputs": safe(inputs),
        "approval": approval,
        "trace_id": trace[0],
        "span_id": trace[1],
    }
    try:
        step_id = records.begin(context.state, values, without_secrets(said))
    except Exception as exc:
        logger.warning("an agent step could not be recorded, so it is not done", exc_info=True)
        raise RecordUnavailable() from exc
    outer, held = _STEP.get(), Step(step_id, kb_id)
    token = _STEP.set(held)
    with agent_session.bound(session), tally() as spent:
        try:
            yield held
        except BaseException as exc:
            refused = isinstance(exc, (ServiceError, PermissionError))
            _finish(
                context,
                held,
                records.REFUSED if refused else records.FAILED,
                spent,
                error=str(exc)[:400] if refused else type(exc).__name__,
            )
            raise
        else:
            _finish(context, held, records.DONE, spent)
        finally:
            _STEP.reset(token)
            if outer is not None:
                outer.inner += int(spent.micros)


def _private(context: ServiceContext, bases: Iterable[str | None]) -> str | None:
    return next((one for kb_id in bases if (one := private_owner(context, kb_id))), None)


def safe(value: Any) -> Any:
    if isinstance(value, str):
        return without_secrets(value)
    if isinstance(value, dict):
        return {str(key): safe(one) for key, one in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe(one) for one in value]
    return value


@contextmanager
def action(
    context: ServiceContext, session: str, who: str, does: dict[str, Any], **given: Any
) -> Iterator[Step]:
    known = agent_actions.require(str(does["do"]))
    inputs = {key: value for key, value in does.items() if key != "do"}
    with step(
        context,
        session,
        who,
        ACTION,
        known.name,
        needs=known.right,
        level=known.level,
        inputs=inputs,
        **given,
    ) as held:
        yield held


def _finish(context: ServiceContext, held: Step, how: str, spent: Any, **more: Any) -> None:
    try:
        records.finish(
            context.state,
            held.id,
            how,
            result=safe(held.result),
            undo=held.undo if how == records.DONE else None,
            used=safe(held.used),
            replied=without_secrets(held.replied),
            cost_micros=max(0, int(spent.micros) - held.inner),
            kb_id=held.kb_id,
            private_owner=_private(context, (held.kb_id, *held.bases)),
            **more,
        )
    except Exception:
        logger.warning("how agent step %s ended could not be recorded", held.id, exc_info=True)
