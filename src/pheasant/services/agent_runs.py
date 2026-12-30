from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import Any

from pheasant import cancel_scope
from pheasant.persistence import agent_runs as store
from pheasant.persistence import approvals as approval_store
from pheasant.security.authorization import require_permission
from pheasant.services import (
    ServiceContext,
    acting,
    action_sets,
    agent_gate,
    agent_page,
    agent_session,
    agent_sessions,
    agent_settings,
    agent_talk,
    approvals,
)
from pheasant.services.errors import (
    InvalidRequest,
    RunLimit,
    RunNotFound,
    RunSettled,
    ServiceError,
)

logger = logging.getLogger(__name__)
WORKERS = 8
BEAT_SECONDS = 1.0
PAGE = 50
_POOL: ThreadPoolExecutor | None = None
_LOCK = threading.Lock()


def _pool() -> ThreadPoolExecutor:
    global _POOL
    with _LOCK:
        if _POOL is None:
            _POOL = ThreadPoolExecutor(WORKERS, thread_name_prefix="pheasant-agent-run")
        return _POOL


def start(
    context: ServiceContext,
    text: str,
    *,
    session: str | None = None,
    scope: str | None = None,
    knowledge_base: str | None = None,
    settings: dict[str, Any] | None = None,
    channel: str = "api",
    tz: str = "UTC",
    page: dict[str, Any] | str | None = None,
    set: str | None = None,
    values: dict[str, Any] | None = None,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    said = str(text or "").strip()
    if set:
        held_set = action_sets.find(context, set)
        said = said or f"Run {held_set['name']}"
    if not said:
        raise InvalidRequest("Say what you want.")
    agent_page.given(page)
    who, most = acting.person(None), int(agent_settings.rules(context).runs_per_person)
    if store.open_count(context.state, who) >= most:
        raise RunLimit(most)
    held = agent_sessions.open_for(
        context,
        session,
        agent_sessions.ASK if scope == "knowledge_base" else agent_sessions.AGENT,
        channel,
    )
    asked = {
        "text": said[: agent_talk.MOST_TEXT],
        "scope": scope or "workspace",
        "knowledge_base": knowledge_base,
        "settings": settings,
        "tz": tz,
        **({"page": page} if page else {}),
        **({"set": held_set["id"], "values": values or {}} if set else {}),
    }
    kept = acting.sign_in(context)
    run = store.add(context.state, who, held["id"], channel, agent_gate.safe(asked), kept)
    _submit(context, run, who, kept)
    return read(context, run)


def _submit(context: ServiceContext, run: str, who: str, kept: dict[str, Any]) -> None:
    _pool().submit(copy_context().run, _work, context, run, who, kept)


def _work(context: ServiceContext, run: str, who: str, kept: dict[str, Any]) -> None:
    claim = uuid.uuid4().hex
    if not store.claim(context.state, run, claim):
        return
    stop, over = cancel_scope.StopSignal(), threading.Event()
    beat = threading.Thread(
        target=copy_context().run,
        args=(_beat, context, run, claim, stop, over),
        name="pheasant-agent-beat",
        daemon=True,
    )
    beat.start()
    try:
        person = acting.as_person(context, who, kept)
        with person, cancel_scope.bound(stop), agent_session.within(run):
            held = store.get(context.state, run, who) or {}
            found = _say(context, held)
        asked = next((one for one in found["parts"] if one.get("approval")), None)
        store.end(
            context.state,
            run,
            claim,
            store.WAITING if asked else store.DONE,
            reply=found,
            approval=asked["approval"] if asked else None,
        )
    except cancel_scope.Stopped:
        store.end(context.state, run, claim, store.STOPPED)
    except acting.AccessLost as exc:
        store.end(context.state, run, claim, store.FAILED, error=str(exc))
    except (ServiceError, PermissionError) as exc:
        store.end(context.state, run, claim, store.FAILED, error=str(exc)[:400])
    except Exception:  # noqa: BLE001 - a run always reaches a state its person can read
        logger.exception("agent run %s failed", run)
        store.end(context.state, run, claim, store.FAILED, error="It could not be finished.")
    finally:
        over.set()


def _say(context: ServiceContext, held: dict[str, Any]) -> dict[str, Any]:
    asked = held["ask"]
    return agent_talk.reply(
        context,
        agent_talk.Say(
            text=asked["text"],
            tz=asked["tz"],
            channel=held["channel"],
            conversation=held["session_id"],
            by_agent=True,
            knowledge_base=asked["knowledge_base"],
            scope=asked["scope"],
            settings=asked["settings"],
            page=asked.get("page"),
            set=asked.get("set"),
            values=asked.get("values") or {},
        ),
    )


def _beat(context: ServiceContext, run: str, claim: str, stop: Any, over: threading.Event) -> None:
    while not over.wait(BEAT_SECONDS):
        try:
            if not store.beat(context.state, run, claim):
                stop.set("the person", "stopped")
                return
        except Exception:  # noqa: BLE001 - the next beat tries again
            logger.debug("an agent run could not beat", exc_info=True)


def _mine(context: ServiceContext, run: str) -> dict[str, Any]:
    require_permission("knowledge.use")
    held = store.get(context.state, run, acting.person(None))
    if held is None:
        raise RunNotFound(run)
    return held


def _after_approval(context: ServiceContext, held: dict[str, Any]) -> dict[str, Any]:
    if held["state"] != store.WAITING or not held["approval_id"]:
        return held
    asked = approvals.read(context, held["approval_id"])
    if (listed := _of_list(context, held)) is not None:
        return listed
    if asked["state"] in approvals.WAITING:
        return held
    said = (asked["result"] or {}).get("says") or {
        approval_store.DECLINED: "You declined it, so nothing was changed.",
        approval_store.LAPSED: "The card lapsed, so nothing was changed.",
    }.get(asked["state"], "It is done.")
    reply = {**held["reply"], "text": said, "outcome": asked["state"]}
    if step := (asked["result"] or {}).get("step"):
        reply["step"] = step
    store.settled(context.state, held["id"], reply)
    return {**held, "state": store.DONE, "reply": reply}


def _of_list(context: ServiceContext, held: dict[str, Any]) -> dict[str, Any] | None:
    from pheasant.persistence import step_lists
    from pheasant.services import step_runner

    parts = held["reply"].get("parts") or []
    list_id = next((one["list"] for one in parts if one.get("list")), None)
    if list_id is None:
        return None
    now = step_runner.read(context, list_id, by_agent=True)
    parts = [now["part"] if one.get("list") == list_id else one for one in parts]
    reply = {**held["reply"], "parts": parts, "list": list_id}
    if now["state"] in (step_lists.WAITING, step_lists.WORKING):
        return {**held, "reply": reply, "approval_id": now["approval"]}
    reply |= {"text": now["says"] or "Nothing was changed.", "outcome": now["state"]}
    done = [one["step"] for one in now["steps"] if one["step"]]
    if done:
        reply["step"] = done[-1]
    store.settled(context.state, held["id"], reply)
    return {**held, "state": store.DONE, "reply": reply}


def _shown(context: ServiceContext, held: dict[str, Any]) -> dict[str, Any]:
    reply = held["reply"] or {}
    told = {
        "id": held["id"],
        "state": held["state"],
        "session": held["session_id"],
        "said": held["ask"].get("text"),
        "text": reply.get("text"),
        "parts": reply.get("parts") or [],
        "receipt": reply.get("step"),
        "error": held["error"],
        "created_at": held["created_at"],
        "finished_at": held["finished_at"],
    }
    if held["state"] == store.WAITING and held["approval_id"]:
        told["approval"] = held["approval_id"]
        told["link"] = approvals.link(context, held["approval_id"])
    return told


def read(context: ServiceContext, run: str) -> dict[str, Any]:
    return _shown(context, _after_approval(context, _mine(context, run)))


def follow(
    context: ServiceContext, run: str, seconds: float = 0.0, wait: Callable[..., Any] | None = None
) -> dict[str, Any]:
    import time

    until = time.monotonic() + min(max(float(seconds), 0.0), 55.0)
    while True:
        told = read(context, run)
        if told["state"] not in store.OPEN or time.monotonic() >= until:
            return told
        time.sleep(0.25)


def listing(context: ServiceContext) -> dict[str, Any]:
    require_permission("knowledge.use")
    held = store.listed(context.state, acting.person(None), PAGE)
    names = ("id", "state", "session", "said", "created_at", "finished_at")
    return {"runs": [{name: _shown(context, one)[name] for name in names} for one in held]}


def stop(context: ServiceContext, run: str) -> dict[str, Any]:
    held = _mine(context, run)
    if not store.stop(context.state, held["id"]):
        raise RunSettled(held["state"])
    return read(context, run)


def resume(context: ServiceContext, run: str) -> dict[str, Any]:
    held, kept = _mine(context, run), acting.sign_in(context)
    if not store.again(context.state, held["id"], kept):
        raise RunSettled(held["state"])
    _submit(context, held["id"], held["principal"], kept)
    return read(context, run)
