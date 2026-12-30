from __future__ import annotations

import base64
import logging
import secrets
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant import cancel_scope
from pheasant.a2a import protocol as p
from pheasant.persistence import a2a_store as store
from pheasant.search.media_hits import including_sponsors
from pheasant.security.authorization import PermissionDenied, require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, a2a_answer, a2a_knowledge, a2a_publish, a2a_push
from pheasant.services.errors import (
    AmbiguousDocument,
    AssistantBusy,
    ServiceError,
    UnknownKnowledgeBase,
)

logger = logging.getLogger(__name__)

PAGE, MAX_PAGE = 50, 100
STALE_SECONDS = 180.0
BEAT_SECONDS = 20.0
PERMIT_WAIT_SECONDS = 300.0
ARRIVALS_FIRST_SECONDS = 1.5
ASK = "What would you like to know?"


@dataclass
class Run:
    task: dict[str, Any]
    row: dict[str, Any]
    seq: int = 0
    stop: cancel_scope.StopSignal = field(default_factory=cancel_scope.StopSignal)
    events: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    listeners: list[Callable[[], None]] = field(default_factory=list)
    lock: threading.RLock = field(default_factory=threading.RLock)
    started: float = field(default_factory=time.monotonic)
    first_event_ms: float | None = None
    done: bool = False
    asked: dict[str, Any] | None = None
    agent: Any = None

    @property
    def state(self) -> str:
        return self.task["status"]["state"]


_RUNS: dict[str, Run] = {}
_RUNS_LOCK = threading.Lock()
_POOL: ThreadPoolExecutor | None = None
_ARRIVALS = threading.Condition()
_ARRIVING = 0


@contextmanager
def arriving() -> Iterator[None]:
    global _ARRIVING
    with _ARRIVALS:
        _ARRIVING += 1
    try:
        yield
    finally:
        with _ARRIVALS:
            _ARRIVING -= 1
            if not _ARRIVING:
                _ARRIVALS.notify_all()


def _arrivals_first() -> None:
    with _ARRIVALS:
        _ARRIVALS.wait_for(lambda: not _ARRIVING, ARRIVALS_FIRST_SECONDS)


def _pool(context: ServiceContext) -> ThreadPoolExecutor:
    global _POOL
    with _RUNS_LOCK:
        if _POOL is None:
            _POOL = ThreadPoolExecutor(
                max_workers=int(a2a_publish.settings(context).max_running_tasks),
                thread_name_prefix="pheasant-a2a",
            )
        return _POOL


def running(task_id: str) -> Run | None:
    with _RUNS_LOCK:
        return _RUNS.get(task_id)


def caller() -> str:
    identity = current_identity()
    return str(identity.principal).lower() if identity is not None else "local"


def _knowledge_bases(
    context: ServiceContext, endpoint: str, metadata: dict[str, Any]
) -> tuple[list[str], str | None]:
    if endpoint != a2a_publish.WORKSPACE:
        if a2a_publish.publication(context, endpoint) is not None:
            return [endpoint], None
        owned_agent = a2a_publish.owner_agent(context, endpoint)
        if owned_agent is None:
            raise p.AgentNotFound("no agent answers at this address")
        return [owned_agent[1]["knowledge_base"]], None
    rows = a2a_publish.published_for_caller(context)
    if not rows:
        raise p.AgentNotFound("no agent answers at this address")
    names = [row["kb_id"] for row in rows]
    asked = metadata.get("skillIds") or metadata.get("skillId") or metadata.get("skill")
    if not asked:
        return names, None
    wanted = [asked] if isinstance(asked, str) else asked
    if not isinstance(wanted, list) or not all(isinstance(name, str) for name in wanted):
        raise p.InvalidParams("skillId names one skill of the card", field="metadata.skillId")
    if any(name not in names for name in wanted):
        return [], "That is not a skill of this agent. Its card lists what it answers from."
    return list(dict.fromkeys(wanted)), None


def require_agent(context: ServiceContext, endpoint: str) -> None:
    try:
        require_permission("knowledge.use")
    except PermissionDenied as exc:
        raise p.CallerNotPermitted(str(exc)) from exc
    if endpoint == a2a_publish.WORKSPACE:
        if not a2a_publish.settings(context).enabled or not a2a_publish.published_for_caller(
            context
        ):
            raise p.AgentNotFound("no agent answers at this address")
    elif (
        a2a_publish.publication(context, endpoint) is None
        and a2a_publish.owner_agent(context, endpoint) is None
    ):
        raise p.AgentNotFound("no agent answers at this address")


def _status(state: str, task: dict[str, Any], text: str | None = None) -> dict[str, Any]:
    status: dict[str, Any] = {"state": state, "timestamp": p.now()}
    if text:
        status["message"] = p.agent_message(
            text,
            message_id=str(uuid.uuid4()),
            task_id=task["id"],
            context_id=task["contextId"],
        )
    return status


def _publish(context: ServiceContext, run: Run, event: dict[str, Any]) -> None:
    with run.lock:
        seq = run.seq
        run.seq += 1
        for name in ("statusUpdate", "artifactUpdate"):
            if name in event:
                event[name].setdefault("metadata", {}).update(
                    {"nonce": run.row["nonce"], "sequence": seq}
                )
        store.add_event(context.state, run.task["id"], seq, event)
        run.events.append((seq, event))
        listeners = list(run.listeners)
    for listener in listeners:
        listener()
    a2a_push.notify(context, run.task["id"], run.row["nonce"], seq, event)


def _move(
    context: ServiceContext,
    run: Run,
    state: str,
    text: str | None = None,
    *,
    metadata: dict[str, Any] | None = None,
    **columns: Any,
) -> bool:
    with run.lock:
        if run.done:
            return False
        run.task["status"] = _status(state, run.task, text)
        if not store.save_task(context.state, run.task, **columns):
            held = store.task_row(context.state, run.task["id"])
            if held is not None:
                run.task = held["task"]
            run.done = True
            return False
        run.done = state in p.TERMINAL
        update: dict[str, Any] = {
            "taskId": run.task["id"],
            "contextId": run.task["contextId"],
            "status": run.task["status"],
        }
        if metadata:
            update["metadata"] = dict(metadata)
        _publish(context, run, {"statusUpdate": update})
        return True


def _replayed(message_id: str) -> p.MessageReplayed:
    return p.MessageReplayed(
        "this messageId was already used; a new message needs a new one",
        messageId=message_id,
    )


def _admit(context: ServiceContext, principal: str) -> None:
    settings = a2a_publish.settings(context)
    with _RUNS_LOCK:
        waiting = len(_RUNS)
    if waiting >= int(settings.max_waiting_tasks) + int(settings.max_running_tasks):
        raise p.TooManyTasks("this agent has as many tasks as it can hold; try again shortly")
    limit = int(settings.tasks_per_minute)
    if limit > 0 and store.recent_count(context.state, principal) >= limit:
        raise p.TooManyTasks(f"at most {limit} messages a minute")


def send(
    context: ServiceContext,
    endpoint: str,
    message: p.Incoming,
    *,
    binding: str,
    client: str | None = None,
) -> Run:
    from pheasant.services import workspaces

    require_agent(context, endpoint)
    principal = caller()
    _admit(context, principal)
    held = None
    if message.task_id:
        held = owned(context, endpoint, message.task_id)
        if message.context_id and message.context_id != held["context_id"]:
            raise p.InvalidParams(
                "contextId is not the one this task belongs to", field="message.contextId"
            )
        if held["state"] not in p.INTERRUPTED:
            raise p.UnsupportedOperation(
                "this task is not waiting for a message", taskId=message.task_id
            )
    if message.accepted_modes and not _acceptable(message.accepted_modes):
        raise p.ContentTypeNotSupported(
            "this agent answers in text/markdown, text/plain and application/json"
        )
    task_id = held["task_id"] if held else str(uuid.uuid4())
    if store.claim_message(context.state, principal, message.message_id, task_id) != task_id:
        raise _replayed(message.message_id)
    kb_ids, refusal = _knowledge_bases(context, endpoint, message.metadata)
    if held:
        return _resume(context, held, message, kb_ids, refusal)
    from pheasant.telemetry.interactions import current_event

    event = current_event()
    context_id = message.context_id or str(uuid.uuid4())
    task = {
        "id": task_id,
        "contextId": context_id,
        "status": {"state": p.SUBMITTED, "timestamp": p.now()},
        "history": [_kept(message, task_id, context_id)],
        "metadata": {"nonce": secrets.token_urlsafe(18)},
    }
    row = {
        "endpoint": endpoint,
        "kb_id": kb_ids[0] if len(kb_ids) == 1 else endpoint,
        "workspace_id": workspaces.workspace_of_kb(
            context, None if endpoint == a2a_publish.WORKSPACE else kb_ids[0]
        )
        if endpoint != a2a_publish.WORKSPACE
        else workspaces.caller_workspace_or(context, workspaces.default_workspace(context)),
        "principal": principal,
        "client": (client or "")[:200] or None,
        "binding": binding,
        "message_id": message.message_id,
        "nonce": task["metadata"]["nonce"],
        "question": message.text,
        "trace_id": getattr(event, "trace_id", None),
    }
    store.add_task(context.state, row, task)
    run = Run(task=task, row=row)
    if message.push:
        a2a_push.create(context, task_id, principal, message.push)
    _publish(context, run, {"task": _copy(task)})
    run.first_event_ms = round((time.monotonic() - run.started) * 1000, 1)
    _begin(context, run, message, kb_ids, refusal)
    return run


def _acceptable(modes: tuple[str, ...]) -> bool:
    ours = {"text/markdown", "text/plain", "application/json"}
    for mode in modes:
        name = mode.split(";", 1)[0].strip().lower()
        if name in ours or name in ("*/*", "text/*", "application/*", "text"):
            return True
    return False


def _kept(message: p.Incoming, task_id: str, context_id: str) -> dict[str, Any]:
    return {**message.message, "taskId": task_id, "contextId": context_id}


def _copy(task: dict[str, Any]) -> dict[str, Any]:
    from copy import deepcopy

    return deepcopy(task)


def _resume(
    context: ServiceContext,
    held: dict[str, Any],
    message: p.Incoming,
    kb_ids: list[str],
    refusal: str | None,
) -> Run:
    task = held["task"]
    asked = (task["status"].get("message") or None) if held["state"] in p.INTERRUPTED else None
    history = list(task.get("history") or [])
    if asked:
        history.append(asked)
    history.append(_kept(message, task["id"], task["contextId"]))
    task["history"] = history
    question = f"{held['question']}\n{message.text}".strip()
    task["status"] = {"state": p.SUBMITTED, "timestamp": p.now()}
    if not store.save_task(context.state, task, expected=tuple(p.INTERRUPTED), question=question):
        raise p.UnsupportedOperation("this task is not waiting for a message", taskId=task["id"])
    row = {name: held[name] for name in ("endpoint", "kb_id", "workspace_id", "principal", "nonce")}
    run = Run(task=task, row={**row, "question": question})
    run.seq = store.next_seq(context.state, task["id"])
    if message.push:
        a2a_push.create(context, task["id"], held["principal"], message.push)
    _publish(context, run, {"task": _copy(task)})
    _begin(context, run, message, kb_ids, refusal)
    return run


def _begin(
    context: ServiceContext,
    run: Run,
    message: p.Incoming,
    kb_ids: list[str],
    refusal: str | None,
) -> None:
    question = run.row["question"]
    limit = int(a2a_publish.settings(context).question_chars)
    served = a2a_publish.owner_agent(context, run.row["endpoint"])
    if served is not None:
        run.agent = served[0]
        run.asked = run.agent.structured(message)
        if run.asked is not None and "context" in run.asked:
            run.asked["session"] = f"a2a-{run.task['contextId']}"[:200]
        refusal = refusal or run.agent.refusal(message)
    elif run.row["endpoint"] != a2a_publish.WORKSPACE:
        run.agent = a2a_knowledge.agent_for(kb_ids, question, message.metadata)
        run.asked = run.agent.asked if run.agent and a2a_answer.plain(question) else None
    if refusal:
        _move(context, run, p.REJECTED, refusal)
        return
    if run.asked is None and not a2a_answer.plain(question):
        _move(context, run, p.INPUT_REQUIRED, ASK)
        return
    if len(question) > limit:
        _move(context, run, p.REJECTED, f"A question is at most {limit} characters")
        return
    with _RUNS_LOCK:
        _RUNS[run.task["id"]] = run
    depth = message.metadata.get("depth")
    wanted = message.metadata.get("include_sponsors")
    with including_sponsors(wanted if isinstance(wanted, bool) else None):
        ambient = copy_context()
    try:
        _pool(context).submit(ambient.run, _work, context, run, kb_ids, depth)
    except Exception:
        with _RUNS_LOCK:
            _RUNS.pop(run.task["id"], None)
        _move(context, run, p.FAILED, "This agent is shutting down; try again shortly")
        raise


def _permit(context: ServiceContext, request: Any, run: Run) -> Any:
    from pheasant.services.answer_admission import acquire

    deadline = time.monotonic() + PERMIT_WAIT_SECONDS
    while True:
        run.stop.check()
        try:
            return acquire(context, request, wait=0.5)
        except AssistantBusy:
            if time.monotonic() >= deadline:
                raise


def _row_event(run: Run) -> Any:
    from pheasant.telemetry.interactions import child_event, current_event, process_buffer

    parent = current_event()
    if parent is None or process_buffer() is None:
        return None
    event = child_event(parent, "a2a.task")
    event.query_text = run.row["question"]
    event.session_id = run.task["contextId"][:200]
    event.attributes["kind"] = "question"
    event.attributes["knowledge_base"] = run.row["kb_id"]
    if run.agent is not None:
        event.attributes["private_text"] = True
    event.attributes["a2a"] = {
        "task_id": run.task["id"],
        "endpoint": run.row["endpoint"],
        "caller": run.row["principal"],
    }
    return event


def _work(context: ServiceContext, run: Run, kb_ids: list[str], depth: Any) -> None:
    from contextlib import nullcontext

    from pheasant.telemetry import usage as metering
    from pheasant.telemetry.job_rows import observing

    _arrivals_first()
    task_id = run.task["id"]
    event = _row_event(run)
    started = time.monotonic()
    beat = threading.Event()
    threading.Thread(
        target=copy_context().run,
        args=(_heartbeat, context, run, beat),
        name="pheasant-a2a-beat",
        daemon=True,
    ).start()
    with metering.channel("a2a"), metering.tally() as spent, cancel_scope.bound(run.stop):
        try:
            with observing(event) if event is not None else nullcontext():
                _answer(context, run, kb_ids, depth, event, spent, started)
            if run.stop.is_set():
                _move(context, run, p.CANCELED, "Canceled by the caller")
        except Exception:  # noqa: BLE001 - a task always reaches a state its caller can read
            logger.exception("A2A task %s failed", task_id)
            _move(context, run, p.FAILED, "The answer could not be completed")
        finally:
            beat.set()
            try:
                store.add_cost(
                    context.state,
                    task_id,
                    first_event_ms=run.first_event_ms,
                    **_spent(spent, started),
                )
            finally:
                with _RUNS_LOCK:
                    _RUNS.pop(task_id, None)
                with run.lock:
                    run.done = True
                    listeners = list(run.listeners)
                for listener in listeners:
                    listener()


def _spent(spent: Any, started: float) -> dict[str, Any]:
    return {
        "cost_micros": None if spent.unpriced and not spent.micros else int(spent.micros),
        "tokens": int(spent.input_tokens + spent.output_tokens),
        "duration_ms": round((time.monotonic() - started) * 1000, 1),
    }


def _heartbeat(context: ServiceContext, run: Run, finished: threading.Event) -> None:
    waited = 0.0
    while not finished.wait(1.0):
        waited += 1.0
        try:
            rows = context.state.rows(
                "SELECT cancel_requested, state FROM a2a_tasks WHERE task_id=?", (run.task["id"],)
            )
            if not rows or rows[0]["cancel_requested"] or rows[0]["state"] in p.TERMINAL:
                run.stop.set("the caller", "canceled")
                return
            if waited >= BEAT_SECONDS:
                waited = 0.0
                context.state.execute(
                    "UPDATE a2a_tasks SET updated_at=? WHERE task_id=? AND state IN (?,?)",
                    (store.iso(), run.task["id"], p.SUBMITTED, p.WORKING),
                )
        except Exception:  # noqa: BLE001 - the next beat tries again
            logger.warning("A2A task %s could not beat", run.task["id"], exc_info=True)


def _answer(
    context: ServiceContext,
    run: Run,
    kb_ids: list[str],
    depth: Any,
    event: Any,
    spent: Any,
    started: float,
) -> None:
    from pheasant.connections import environment as connection_environment
    from pheasant.services import assistant, usage_traces

    task = run.task
    if run.asked is not None:
        _rows(context, run, spent, started)
        return
    past = store.context_rows(
        context.state, run.row["principal"], task["contextId"], a2a_answer.MAX_HISTORY
    )
    request = a2a_answer.request(
        run.row["question"],
        kb_ids,
        context_id=task["contextId"],
        past=a2a_answer.history(past, run.row["endpoint"]),
        depth=depth,
    )
    if not _move(context, run, p.WORKING, "Reading the sources"):
        return
    seen: set[str] = set()

    def on_step(step: Any) -> None:
        if run.stop.is_set():
            return
        text, metadata = a2a_answer.step_text(step)
        if text in seen:
            return
        seen.add(text)
        _move(context, run, p.WORKING, text, metadata=metadata)

    permit = None
    try:
        permit = _permit(context, request, run)
        payload = assistant.answer(
            context, request, env=connection_environment(), permit=permit, on_step=on_step
        )
        run.stop.check()
        if event is not None:
            event.answer_text = str(payload.get("answer") or "") or None
            usage_traces.annotate_answer(request, payload, event=event)
        artifact = a2a_answer.artifact(context, task["id"], payload)
    except cancel_scope.Stopped:
        return
    except AmbiguousDocument as exc:
        _move(context, run, p.INPUT_REQUIRED, str(exc))
        return
    except (UnknownKnowledgeBase, PermissionDenied):
        _move(context, run, p.REJECTED, "This agent does not answer that caller")
        return
    except ServiceError as exc:
        failed = exc.retryable or exc.status >= 500
        _move(context, run, p.FAILED if failed else p.REJECTED, str(exc))
        return
    finally:
        if permit is not None:
            permit.release()
    _complete(context, run, artifact, spent, started)


def _rows(context: ServiceContext, run: Run, spent: Any, started: float) -> None:
    if not _move(context, run, p.WORKING, getattr(run.agent, "working", "Reading your AI history")):
        return
    try:
        found = run.agent.read(context, run.asked)
    except ServiceError as exc:
        failed = exc.retryable or exc.status >= 500
        _move(context, run, p.FAILED if failed else p.REJECTED, str(exc))
        return
    pending = getattr(run.agent, "pending", None)
    if pending is not None and (ask := pending(found)):
        _move(context, run, p.INPUT_REQUIRED, ask)
        return
    if pending is not None and "text" in found:
        artifact = {
            "artifactId": f"reply-{run.task['id']}",
            "name": "reply",
            "description": "What the agent said, then the same as typed parts",
            "parts": [p.text_part(str(found["text"])), p.data_part(found, kind="reply")],
        }
        _complete(context, run, artifact, spent, started)
        return
    artifact = {
        "artifactId": f"rows-{run.task['id']}",
        "name": str(run.asked["view"]),
        "description": "The same rows the HTTP address returns",
        "parts": [p.data_part(found, kind=str(run.asked["view"]))],
    }
    _complete(context, run, artifact, spent, started)


def _complete(
    context: ServiceContext, run: Run, artifact: dict[str, Any], spent: Any, started: float
) -> None:
    task = run.task
    if run.stop.is_set():
        return
    with run.lock:
        if run.done:
            return
        task["artifacts"] = [artifact]
        _publish(
            context,
            run,
            {
                "artifactUpdate": {
                    "taskId": task["id"],
                    "contextId": task["contextId"],
                    "artifact": artifact,
                    "append": False,
                    "lastChunk": True,
                }
            },
        )
        _move(context, run, p.COMPLETED, **_spent(spent, started))


def owned(context: ServiceContext, endpoint: str, task_id: str | None) -> dict[str, Any]:
    task_id = p.identifier(task_id, "id", required=True)
    row = store.task_row(context.state, str(task_id))
    if row is None or row["principal"] != caller() or row["endpoint"] != endpoint:
        raise p.TaskNotFound("no task under that id", taskId=task_id)
    return row


def get(
    context: ServiceContext, endpoint: str, task_id: str | None, length: int | None = None
) -> dict[str, Any]:
    require_agent(context, endpoint)
    return p.trimmed(owned(context, endpoint, task_id)["task"], length)


def cancel(context: ServiceContext, endpoint: str, task_id: str | None) -> dict[str, Any]:
    require_agent(context, endpoint)
    row = owned(context, endpoint, task_id)
    if row["state"] in p.TERMINAL:
        raise p.TaskNotCancelable("this task has already ended", taskId=row["task_id"])
    store.request_cancel(context.state, row["task_id"])
    run = running(row["task_id"])
    if run is None:
        run = Run(task=row["task"], row=row)
        run.seq = store.next_seq(context.state, row["task_id"])
    run.stop.set(caller(), "canceled")
    if not _move(context, run, p.CANCELED, "Canceled by the caller"):
        now = store.task_row(context.state, row["task_id"]) or row
        if now["state"] != p.CANCELED:
            raise p.TaskNotCancelable("this task has already ended", taskId=row["task_id"])
        return now["task"]
    return _copy(run.task)


def stop(context: ServiceContext, task_id: str, why: str) -> None:
    store.request_cancel(context.state, task_id)
    run = running(task_id)
    if run is None:
        row = store.task_row(context.state, task_id)
        if row is None:
            return
        run = Run(task=row["task"], row=row)
        run.seq = store.next_seq(context.state, task_id)
    run.stop.set(caller(), "canceled")
    _move(context, run, p.CANCELED, why)


def _token(row: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(f"{row['updated_at']}|{row['task_id']}".encode()).decode()


def _cursor(value: Any) -> tuple[str, str] | None:
    if not value:
        return None
    try:
        at, _, task_id = base64.urlsafe_b64decode(str(value).encode()).decode().partition("|")
    except (ValueError, UnicodeDecodeError) as exc:
        raise p.InvalidParams("pageToken is not one this agent gave", field="pageToken") from exc
    if not task_id:
        raise p.InvalidParams("pageToken is not one this agent gave", field="pageToken")
    return at, task_id


def listing(context: ServiceContext, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
    require_agent(context, endpoint)
    where: dict[str, Any] = {"principal": caller(), "endpoint": endpoint}
    if params.get("contextId"):
        where["context_id"] = p.identifier(params["contextId"], "contextId")
    if params.get("status") and params["status"] != "TASK_STATE_UNSPECIFIED":
        if params["status"] not in p.STATES:
            raise p.InvalidParams("status is a task state", field="status")
        where["state"] = params["status"]
    try:
        size = int(params.get("pageSize") or PAGE)
    except (TypeError, ValueError) as exc:
        raise p.InvalidParams("pageSize is a whole number", field="pageSize") from exc
    if not 1 <= size <= MAX_PAGE:
        raise p.InvalidParams(f"pageSize is 1 to {MAX_PAGE}", field="pageSize")
    since = params.get("statusTimestampAfter")
    if since:
        try:
            moment = datetime.fromisoformat(str(since).replace("Z", "+00:00"))
        except ValueError as exc:
            raise p.InvalidParams(
                "statusTimestampAfter is a timestamp", field="statusTimestampAfter"
            ) from exc
        since = store.iso(moment if moment.tzinfo else moment.replace(tzinfo=UTC))
    rows, total = store.list_tasks(
        context.state, where, limit=size + 1, after=_cursor(params.get("pageToken")), since=since
    )
    shown = []
    keep = str(params.get("includeArtifacts") or "").lower() in ("true", "1")
    for row in rows[:size]:
        task = p.trimmed(row["task"], p.history_length(params.get("historyLength")))
        if not keep:
            task.pop("artifacts", None)
        shown.append(task)
    return {
        "tasks": shown,
        "nextPageToken": _token(rows[size - 1]) if len(rows) > size else "",
        "pageSize": size,
        "totalSize": total,
    }


def push(
    context: ServiceContext, endpoint: str, operation: str, params: dict[str, Any]
) -> dict[str, Any]:
    require_agent(context, endpoint)
    row = owned(context, endpoint, params.get("taskId"))
    task_id = row["task_id"]
    if operation == p.PUSH_CREATE:
        return a2a_push.create(context, task_id, caller(), params)
    if operation == p.PUSH_GET:
        return a2a_push.one(context, task_id, p.identifier(params.get("id"), "id"))
    if operation == p.PUSH_LIST:
        return {"configs": a2a_push.listed(context, task_id), "nextPageToken": ""}
    store.drop_push(
        context.state, task_id, str(p.identifier(params.get("id"), "id", required=True))
    )
    return {}


def recent(
    context: ServiceContext, knowledge_base: str | None = None, limit: int = 50
) -> dict[str, Any]:
    from pheasant.services.usage import is_operator

    kb_id = context.knowledge_base(knowledge_base)
    require_permission("sources.manage")
    if not a2a_publish._may_publish(context, kb_id):
        raise PermissionDenied("sources.manage")
    rows, total = store.list_tasks(
        context.state, {"kb_id": kb_id}, limit=max(1, min(int(limit), 200))
    )
    priced = is_operator(context.config)
    names = (
        "task_id",
        "context_id",
        "endpoint",
        "principal",
        "client",
        "binding",
        "state",
        "question",
        "tokens",
        "duration_ms",
        "first_event_ms",
        "trace_id",
        "created_at",
        "completed_at",
    )
    shown = []
    for row in rows:
        item = {name: row[name] for name in names}
        item["surface"] = "a2a"
        item["knowledge_base"] = row["kb_id"]
        if row["endpoint"] not in (row["kb_id"], a2a_publish.WORKSPACE):
            continue
        if priced:
            item["cost_micros"] = row["cost_micros"]
        shown.append(item)
    return {"knowledge_base": kb_id, "tasks": shown, "total": total}


def beat(context: ServiceContext) -> None:
    before = store.iso(datetime.now(UTC) - timedelta(seconds=STALE_SECONDS))
    for held in store.stale(context.state, before):
        if running(held["task_id"]) is not None:
            continue
        row = store.task_row(context.state, held["task_id"])
        if row is None:
            continue
        run = Run(task=row["task"], row=row)
        run.seq = store.next_seq(context.state, held["task_id"])
        _move(context, run, p.FAILED, "The server restarted before this finished; ask again")
    store.prune(context.state, int(a2a_publish.settings(context).task_retention_days))
