from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextvars import Context, copy_context
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant import cancel_scope
from pheasant.assistant import manage_words as words
from pheasant.assistant.request_reader import Step
from pheasant.persistence import approvals as approval_store
from pheasant.persistence import step_lists as store
from pheasant.persistence import workspace_scope
from pheasant.security.authorization import PermissionDenied, require_permission
from pheasant.security.authorization import told as in_words
from pheasant.services import (
    ServiceContext,
    acting,
    agent_actions,
    agent_scope,
    agent_session,
    agent_sessions,
    agent_settings,
    approvals,
    deleting,
    kb_scope,
    manage_talk,
    step_cards,
    step_follow,
)
from pheasant.services.errors import (
    ApprovalSettled,
    InvalidRequest,
    ListNotFound,
    ListSettled,
    PersonNeeded,
    RunLimit,
    ServiceError,
)

logger = logging.getLogger(__name__)
DOES = ("press", "decline", "stop", "go_on", "undo", "fix")
SIDE_BY_SIDE = 3
WORKERS = 4
MOST_MISSED = 30
BEAT_SECONDS = 5.0
LOOK_SECONDS = 2.0
CHANGED = "This is different from what the card showed, so it waits for you."
STOPPED_BY = "This waits for step {n}, which did not work."
_WORKED = (store.DONE, store.FOLLOWING)
_WAKER = threading.Lock()
_WATCHED: dict[str, tuple[ServiceContext, Context]] = {}
_MISSED: dict[str, int] = {}
_THREAD: threading.Thread | None = None


def _mine(context: ServiceContext, list_id: str) -> dict[str, Any]:
    require_permission("knowledge.use")
    held = store.get(context.state, list_id, approvals._names(context))
    if held is None:
        raise ListNotFound(list_id)
    return held


def of_approval(context: ServiceContext, approval: str) -> dict[str, Any] | None:
    return store.of_approval(context.state, approval, approvals._names(context))


def _scope(context: ServiceContext, held: Mapping[str, Any]) -> agent_scope.Scope:
    return agent_scope.resolve(context, held["scope"], held["kb_id"])


def read(context: ServiceContext, list_id: str, by_agent: bool = False) -> dict[str, Any]:
    held = _mine(context, list_id)
    if held["state"] == store.WORKING:
        watch(context, list_id)
    return told(context, held["id"], by_agent)


def told(context: ServiceContext, list_id: str, by_agent: bool = False) -> dict[str, Any]:
    shown = step_cards.part(context, list_id, by_agent)
    held = store.by_id(context.state, list_id) or {}
    rows = shown["steps"]
    return {
        "id": list_id,
        "title": shown["list_title"],
        "state": shown["list_state"],
        "session": shown["session"],
        "set": held.get("set_id"),
        "says": says(rows),
        "steps": rows,
        "can_stop": shown["list_state"] in (store.WORKING, store.WAITING),
        "can_go_on": shown["list_state"] in (store.STOPPED, store.ENDED)
        and any(one["state"] in (store.READY, store.FAILED, store.UNSURE) for one in rows),
        "can_undo": any(one["can_undo"] for one in rows),
        "presses": shown["presses"],
        "press_says": shown["press_says"],
        "approval": shown.get("approval"),
        "link": shown.get("link"),
        "code": shown["code"],
        "part": shown,
        "timing": {
            name: held.get(name)
            for name in ("created_at", "pressed_at", "first_done_at", "finished_at")
        },
    }


def follow(context: ServiceContext, list_id: str, seconds: float = 0.0) -> dict[str, Any]:
    until = time.monotonic() + min(max(float(seconds), 0.0), 55.0)
    while True:
        now = read(context, list_id)
        if now["state"] != store.WORKING or time.monotonic() >= until:
            return now
        time.sleep(0.25)


def see_through(
    context: ServiceContext, list_id: str, seconds: float, check: Callable[[], Any]
) -> None:
    until = time.monotonic() + seconds
    while True:
        rows = store.steps(context.state, list_id)
        busy = any(one["state"] in (store.RUNNING, store.FOLLOWING) for one in rows)
        next_up = any(one["state"] == store.READY and one["pressed"] for one in rows)
        if not (busy and next_up) or time.monotonic() >= until:
            return
        check()
        time.sleep(1.0)
        advance(context, list_id, here=True)


def change(
    context: ServiceContext,
    list_id: str,
    do: str,
    *,
    steps: Iterable[int] | None = None,
    skip: Iterable[int] = (),
    approval: str | None = None,
    step: int | None = None,
    values: Mapping[str, Any] | None = None,
    channel: str = "api",
) -> dict[str, Any]:
    if do == "press":
        return press(context, list_id, steps, approval=approval, channel=channel)
    if do == "decline":
        return decline(context, list_id)
    if do == "stop":
        return stop(context, list_id)
    if do == "go_on":
        return go_on(context, list_id, steps, skip, channel)
    if do == "undo":
        return undo_all(context, list_id, channel)
    if do == "fix":
        if step is None or not values:
            raise InvalidRequest("Say which step and its values.")
        return fix(context, list_id, int(step), values)
    raise InvalidRequest(f"do is one of {', '.join(DOES)}.")


def listing(context: ServiceContext, limit: int = 50) -> dict[str, Any]:
    require_permission("knowledge.use")
    names = ("id", "title", "state", "session_id", "set_id", "created_at", "finished_at")
    held = store.listed(context.state, approvals._names(context), limit)
    return {"lists": [{name: one[name] for name in names} for one in held]}


def says(rows: Iterable[Mapping[str, Any]]) -> str:
    said = []
    for one in rows:
        if one["state"] in (store.DONE, store.FOLLOWING, store.UNDONE) and one.get("says"):
            said.append(str(one["says"]))
        elif one["state"] in (store.FAILED, store.UNSURE) and one.get("error"):
            said.append(f"{one['title']}: {one['error']}")
    return " ".join(said)


def press(
    context: ServiceContext,
    list_id: str,
    numbers: Iterable[int] | None = None,
    *,
    approval: str | None = None,
    channel: str = "api",
    how: str = "pressed",
) -> dict[str, Any]:
    held = _mine(context, list_id)
    asked = approval_store.get(
        context.state, approval or held["approval_id"] or "", approvals._names(context)
    )
    if asked is None or asked["id"] != held["approval_id"]:
        raise ApprovalSettled(asked["state"] if asked else approval_store.DONE)
    asked = approvals._lapsed(asked)
    if asked["state"] != approval_store.WAITING:
        raise ApprovalSettled(asked["state"])
    rows, second = store.steps(context.state, list_id), step_cards.second_press(context)
    open_to = [one for group in step_cards.to_press(rows, second).values() for one in group]
    if numbers is None:
        chosen = _allowed(context, step_cards.first_class(rows, second), asked)
    else:
        wanted = set(numbers)
        chosen = [one for one in open_to if one["n"] in wanted]
        if wanted - {one["n"] for one in chosen}:
            raise InvalidRequest("Those steps do not wait for a press.")
        if _allowed(context, chosen, asked) != chosen:
            raise PersonNeeded(approvals.link(context, asked["id"]))
    most = int(agent_settings.rules(context).runs_per_person)
    if (
        held["state"] != store.WORKING
        and store.open_count(context.state, held["principal"]) >= most
    ):
        raise RunLimit(most)
    if not approval_store.start(context.state, asked["id"], acting.person(None), how):
        raise ApprovalSettled(approval_store.DONE)
    by = {"by": acting.person(None), "how": how, "channel": channel, "id": asked["id"]}
    taken = [one["n"] for one in chosen]
    if not store.press(context.state, list_id, taken, by, acting.sign_in(context)):
        raise ListSettled(held["state"])
    advance(context, list_id, here=True)
    return told(context, list_id)


def _allowed(
    context: ServiceContext, rows: list[dict[str, Any]], asked: dict[str, Any]
) -> list[dict[str, Any]]:
    kept = []
    for one in rows:
        level = int(one["shown"].get("level") or 0)
        if level >= agent_actions.REACH and not approvals.may_press({**asked, "level": level}):
            continue
        kept.append(one)
    if rows and not kept:
        raise PersonNeeded(approvals.link(context, asked["id"]))
    return kept


def press_quietly(context: ServiceContext, list_id: str, how: str, channel: str) -> bool:
    held = _mine(context, list_id)
    rows = store.steps(context.state, list_id)
    chosen = [
        one["n"]
        for one in rows
        if one["state"] == store.READY
        and step_cards.of_class(one["shown"], True) == step_cards.PLAIN
        and not one["shown"].get("from_web")
    ]
    if not chosen:
        return False
    if held["approval_id"] and not approval_store.start(
        context.state, held["approval_id"], held["principal"], how
    ):
        return False
    by = {"by": held["principal"], "how": how, "channel": channel}
    if not store.press(context.state, list_id, chosen, by, acting.sign_in(context)):
        return False
    advance(context, list_id, here=True)
    return True


def advance(context: ServiceContext, list_id: str, here: bool = False) -> None:
    while True:
        claim = uuid.uuid4().hex
        taken = store.claim(context.state, list_id, claim)
        if taken is None:
            watch(context, list_id)
            return
        held, _ = taken
        over = threading.Event()
        beat = threading.Thread(
            target=copy_context().run,
            args=(_beat, context, list_id, claim, over),
            name="pheasant-agent-list-beat",
            daemon=True,
        )
        beat.start()
        to = store.STOPPED
        try:
            if here:
                to = _walk(context, held, claim)
            else:
                by = str((held["press"] or {}).get("by") or held["principal"])
                with acting.as_person(context, by, held["identity"]):
                    to = _walk(context, held, claim)
        except acting.AccessLost as exc:
            _refuse_rest(context, list_id, str(exc))
            to = store.ENDED
        except cancel_scope.Stopped:
            to = store.STOPPED
        except Exception:  # noqa: BLE001 - a list always reaches a state its person can read
            logger.exception("agent list %s stopped", list_id)
        finally:
            over.set()
        if to != store.WORKING:
            _close(context, held, to)
        if not store.release(context.state, list_id, claim, to):
            return
        if to == store.WORKING:
            _ask_again(context, list_id)
            watch(context, list_id)
            return
        if to == store.WAITING and _runnable(store.steps(context.state, list_id)):
            store.press(context.state, list_id, (), held["press"] or {}, held["identity"] or {})
            continue
        return


def _beat(context: ServiceContext, list_id: str, claim: str, over: threading.Event) -> None:
    while not over.wait(BEAT_SECONDS):
        try:
            if store.beat(context.state, list_id, claim) is None:
                return
        except Exception:  # noqa: BLE001 - the next beat tries again
            logger.debug("an agent list could not beat", exc_info=True)


def _refuse_rest(context: ServiceContext, list_id: str, why: str) -> None:
    for one in store.steps(context.state, list_id):
        if one["state"] == store.READY and one["pressed"]:
            store.end_step(context.state, list_id, one["n"], store.FAILED, {"error": why})


def _walk(context: ServiceContext, held: dict[str, Any], claim: str) -> str:
    list_id = held["id"]
    scope = _scope(context, held)
    with agent_session.bound(held["session_id"]), kb_scope.bound(scope.here):
        while True:
            now = store.beat(context.state, list_id, claim)
            if now is None or now["stopping"]:
                return store.STOPPED
            rows = store.steps(context.state, list_id)
            _look(context, list_id, rows)
            rows = store.steps(context.state, list_id)
            _give_up(context, list_id, rows)
            rows = store.steps(context.state, list_id)
            going = [one for one in rows if one["state"] == store.FOLLOWING]
            ready = _runnable(rows)
            if not ready or len(going) >= SIDE_BY_SIDE:
                if going:
                    return store.WORKING
                if any(one["state"] == store.READY for one in rows):
                    return store.WAITING
                fine = all(one["state"] in (store.DONE, store.UNDONE) for one in rows)
                return store.DONE if fine else store.ENDED
            _one(context, held, claim, ready[0], rows, scope)


def _met(one: Mapping[str, Any], by_n: Mapping[int, Mapping[str, Any]]) -> bool:
    return all(
        by_n[n]["state"] in (store.DONE, store.UNDONE)
        or (one["goes_on"] and by_n[n]["state"] in store.OVER)
        for n in one["after"] or ()
        if n in by_n
    )


def _runnable(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_n = {one["n"]: one for one in rows}
    return [
        one for one in rows if one["state"] == store.READY and one["pressed"] and _met(one, by_n)
    ]


def _give_up(context: ServiceContext, list_id: str, rows: list[dict[str, Any]]) -> None:
    by_n = {one["n"]: one for one in rows}
    for one in rows:
        if one["state"] != store.READY or one["goes_on"]:
            continue
        lost = [
            n
            for n in one["after"] or ()
            if n in by_n
            and by_n[n]["state"] in store.OVER
            and by_n[n]["state"] not in (store.DONE, store.UNDONE)
        ]
        if lost and one["pressed"]:
            why = STOPPED_BY.format(n=lost[0])
            store.end_step(context.state, list_id, one["n"], store.SKIPPED, {"error": why})
            one["state"] = store.SKIPPED


def _look(context: ServiceContext, list_id: str, rows: list[dict[str, Any]]) -> None:
    for one in rows:
        if one["state"] != store.FOLLOWING:
            continue
        result = dict(one["result"])
        try:
            seen = step_follow.look(context, result["job"])
        except Exception:  # noqa: BLE001 - the next look tries again
            logger.warning("a followed job could not be read", exc_info=True)
            continue
        if seen.state == step_follow.GOING:
            if seen.says != result.get("share"):
                result["share"] = seen.says
                store.end_step(context.state, list_id, one["n"], store.FOLLOWING, result)
            continue
        result.pop("share", None)
        if seen.state == step_follow.WELL:
            if seen.says and result["job"].get("kind") == step_follow.SYNC:
                result["says"] = f"{result['says']} {seen.says}"
            store.end_step(context.state, list_id, one["n"], store.DONE, result)
        else:
            result["error"] = seen.says or "It did not end well."
            store.end_step(context.state, list_id, one["n"], store.FAILED, result)


def _one(
    context: ServiceContext,
    held: dict[str, Any],
    claim: str,
    one: dict[str, Any],
    rows: list[dict[str, Any]],
    scope: agent_scope.Scope,
) -> None:
    list_id, n = held["id"], one["n"]
    fail = (ServiceError, PermissionDenied)
    if one["said"]["do"] in words.READS:
        _read_step(context, held, claim, one, scope)
        return
    deletes = one["approval_id"] is not None
    if not deletes:
        try:
            action, shown, seen, items = _now(context, one, scope)
        except fail as exc:
            store.end_step(context.state, list_id, n, store.FAILED, {"error": in_words(exc)})
            return
        if seen != one["seen"] or items:
            fresh = not one["seen"]
            quiet = fresh and step_cards.of_class(shown, True) == step_cards.PLAIN and not items
            if not quiet:
                note = {} if fresh else {"changed": CHANGED}
                store.show_again(context.state, list_id, n, action, {**shown, **note}, seen, False)
                if items:
                    row = step_cards.Row(
                        n, _said(one), shown=shown, action=action, deletes=items, seen=seen
                    )
                    step_cards.own_approval(context, held, row, scope)
                return
            store.show_again(context.state, list_id, n, action, shown, seen, True)
            one = {**one, "action": action, "shown": shown, "seen": seen}
    kin = _kin(context, one, rows, scope)
    if not store.begin_step(context.state, list_id, claim, n):
        return
    try:
        done = _do(context, held, one)
    except fail as exc:
        store.end_step(context.state, list_id, n, store.FAILED, {"error": in_words(exc)})
        return
    except cancel_scope.Stopped:
        store.end_step(context.state, list_id, n, store.UNSURE, {})
        raise
    except Exception:  # noqa: BLE001 - one broken step never takes the list with it
        logger.exception("step %s of agent list %s failed", n, list_id)
        store.end_step(context.state, list_id, n, store.FAILED, {"error": "It did not work."})
        return
    if done.get("left"):
        _next_part(context, held, one, done, scope)
        return
    result = {name: done[name] for name in ("says", "open", "can_undo", "deleted") if name in done}
    job = _job(one, done)
    if job:
        result["job"] = job
    to = store.FOLLOWING if job else store.DONE
    store.end_step(context.state, list_id, n, to, result, done.get("step"))
    _settle_kin(context, list_id, kin, scope)


def _said(one: Mapping[str, Any]) -> Step:
    values = {key: value for key, value in one["said"].items() if key != "do"}
    return Step(one["said"]["do"], values, tuple(one["after"] or ()), bool(one["goes_on"]))


def _now(
    context: ServiceContext, one: dict[str, Any], scope: agent_scope.Scope
) -> tuple[dict[str, Any], dict[str, Any], str, list[deleting.Item]]:
    action = one["action"]
    if not action:
        action = step_cards.resolve(context, _said(one), scope)
    shown, seen, items = step_cards.show(context, manage_talk.checked(action), scope)
    return action, shown, seen, items


def _kin(
    context: ServiceContext,
    one: dict[str, Any],
    rows: list[dict[str, Any]],
    scope: agent_scope.Scope,
) -> list[dict[str, Any]]:
    kin = []
    for later in rows:
        if later["state"] != store.READY or not later["action"] or later["approval_id"]:
            continue
        if later["n"] == one["n"] or one["n"] not in (later["after"] or ()):
            continue
        try:
            _, _, seen, _ = _now(context, later, scope)
        except (ServiceError, PermissionDenied):
            continue
        if seen == later["seen"]:
            kin.append(later)
    return kin


def _settle_kin(
    context: ServiceContext, list_id: str, kin: list[dict[str, Any]], scope: agent_scope.Scope
) -> None:
    for later in kin:
        try:
            action, shown, seen, _ = _now(context, later, scope)
        except (ServiceError, PermissionDenied):
            continue
        same = (
            shown["title"] == later["shown"]["title"] and shown["level"] == later["shown"]["level"]
        )
        if same and seen != later["seen"]:
            store.show_again(
                context.state, list_id, later["n"], action, shown, seen, bool(later["pressed"])
            )


def _press_of(held: Mapping[str, Any]) -> manage_talk.Press:
    by = held["press"] or {}
    trigger = "scheduled" if held["trigger"] == "scheduled" else "asked"
    return manage_talk.Press(
        held["session_id"],
        str(by.get("by") or held["principal"]),
        str(by.get("channel") or "api"),
        str(by.get("how") or "pressed"),
        trigger,
        str(by.get("id") or "") or None,
    )


def _do(context: ServiceContext, held: dict[str, Any], one: dict[str, Any]) -> dict[str, Any]:
    now = store.by_id(context.state, held["id"]) or held
    press = _press_of(now)
    if not one["approval_id"]:
        return manage_talk.act(context, one["action"], press, shown_title=one["shown"]["title"])
    asked = approval_store.get(context.state, one["approval_id"], [held["principal"]])
    if asked is None:
        raise InvalidRequest("What this deletes is not on record any more, so nothing was done.")
    approvals.begin(context, asked, press.how)
    try:
        done = manage_talk.act(context, one["action"], press, asked=asked)
    except BaseException:
        approvals.reopen(context, asked)
        raise
    approvals.finished(context, asked, done)
    return done


def _next_part(
    context: ServiceContext,
    held: dict[str, Any],
    one: dict[str, Any],
    done: dict[str, Any],
    scope: agent_scope.Scope,
) -> None:
    with_left = {**one["shown"], "confirm": f"Delete the next part ({done['left']} left)"}
    store.left_over(context.state, held["id"], one["n"], with_left, {"says": done["says"]})


def _job(one: dict[str, Any], done: dict[str, Any]) -> dict[str, Any]:
    if run := done.get("run"):
        known = agent_actions.of(one["action"]["do"])
        kb_id = str(one["action"].get("knowledge_base") or "")
        return {"do": known.name, "kb_id": kb_id, "run": run, "at": datetime.now(UTC).isoformat()}
    return step_follow.syncs(done.get("reads") or ())


def _read_step(
    context: ServiceContext,
    held: dict[str, Any],
    claim: str,
    one: dict[str, Any],
    scope: agent_scope.Scope,
) -> None:
    from pheasant.services import agent_talk_text, manage_hear, manage_show

    if not store.begin_step(context.state, held["id"], claim, one["n"]):
        return
    try:
        said = _said(one)
        heard = manage_hear.settle(context, words.Managed(said.do, True, dict(said.values)), scope)
        if heard is None or heard.problem:
            raise InvalidRequest((heard and heard.problem) or "I could not look that up.")
        parts = manage_show.show(context, heard, scope)
    except (ServiceError, PermissionDenied) as exc:
        store.end_step(context.state, held["id"], one["n"], store.FAILED, {"error": in_words(exc)})
        return
    result = {"says": agent_talk_text.as_text(parts), "parts": parts}
    store.end_step(context.state, held["id"], one["n"], store.DONE, result)


def _close(context: ServiceContext, held: dict[str, Any], to: str) -> None:
    list_id = held["id"]
    asked = (store.by_id(context.state, list_id) or held)["approval_id"]
    if asked:
        rows = step_cards.told_rows(context, list_id)
        steps = [one["step"] for one in rows if one["step"]]
        result = {"says": says(rows), "list": list_id, "outcome": to}
        if steps:
            result["step"] = steps[-1]
        approval_store.end_running(context.state, asked, result)
    if to != store.STOPPED:
        _ask_again(context, list_id)


def _ask_again(context: ServiceContext, list_id: str) -> None:
    held = store.by_id(context.state, list_id)
    if held is None:
        return
    scope = _scope(context, held)
    with agent_session.bound(held["session_id"]), kb_scope.bound(scope.here):
        step_cards.fill(context, held, scope)
        _ask(context, list_id)


def _ask(context: ServiceContext, list_id: str) -> None:
    held = store.by_id(context.state, list_id)
    rows = store.steps(context.state, list_id)
    waiting = step_cards.first_class(rows, step_cards.second_press(context))
    if held is None or not waiting:
        return
    if held["approval_id"]:
        now = approval_store.get(context.state, held["approval_id"], [held["principal"]])
        if now is not None and now["state"] == approval_store.WAITING:
            return
        if now is not None and now["state"] == approval_store.RUNNING:
            result = {"says": says(step_cards.told_rows(context, list_id)), "list": list_id}
            approval_store.end_running(context.state, held["approval_id"], result)
    step_cards.ask(context, list_id)


def outcome(context: ServiceContext, list_id: str, action: Any) -> dict[str, Any]:
    shown = step_cards.part(context, list_id)
    rows = shown["steps"]
    said = [str(one["says"]) for one in rows if one["state"] in _WORKED and one["says"]]
    parts: list[dict[str, Any]] = []
    for one in store.steps(context.state, list_id):
        parts += (one["result"] or {}).get("parts") or ()
    problems = [one for one in rows if one["state"] in (store.FAILED, store.UNSURE)]
    if problems:
        left = [one["title"] for one in rows if one["state"] not in (*_WORKED, store.READY)]
        why = " ".join(f"{one['error']}" for one in problems)
        text = f"{why} Not done: {'; '.join(left)}."
        parts.append({"type": "text", "text": text, "tone": "problem"})
    if shown["list_state"] in (store.WORKING, store.WAITING, store.STOPPED):
        parts.append(shown)
    done = [one for one in rows if one["state"] in _WORKED and one["step"]]
    return {
        "done": True,
        "action": action,
        "says": " ".join(said),
        "parts": parts,
        "list": list_id,
        "state": shown["list_state"],
        **({"step": done[-1]["step"]} if len(done) == 1 else {}),
        **({"can_undo": True} if len(done) == 1 and done[0]["can_undo"] else {}),
    }


def stop(context: ServiceContext, list_id: str) -> dict[str, Any]:
    held = _mine(context, list_id)
    if not store.stop(context.state, list_id):
        raise ListSettled(held["state"])
    _end_asked(context, held, approval_store.DONE)
    return told(context, list_id)


def decline(context: ServiceContext, list_id: str) -> dict[str, Any]:
    held = _mine(context, list_id)
    rows = store.steps(context.state, list_id)
    waiting = [one for one in rows if one["state"] == store.READY and not one["pressed"]]
    store.skip(context.state, list_id, [one["n"] for one in waiting])
    _end_asked(context, held, approval_store.DECLINED)
    for one in waiting:
        if one["approval_id"]:
            approval_store.end(
                context.state, one["approval_id"], approval_store.DECLINED, {}, acting.person(None)
            )
    if not any(one["state"] in (store.FOLLOWING, store.RUNNING) or one["pressed"] for one in rows):
        store.settle(context.state, list_id, store.ENDED)
    return told(context, list_id)


def _end_asked(context: ServiceContext, held: dict[str, Any], to: str) -> None:
    if held["approval_id"]:
        now = approval_store.get(context.state, held["approval_id"], [held["principal"]])
        if now is not None and now["state"] == approval_store.WAITING:
            approval_store.end(
                context.state, held["approval_id"], to, {"list": held["id"]}, acting.person(None)
            )


def go_on(
    context: ServiceContext,
    list_id: str,
    again: Iterable[int] | None = None,
    skip: Iterable[int] = (),
    channel: str = "api",
) -> dict[str, Any]:
    held = _mine(context, list_id)
    if held["state"] == store.WORKING:
        raise ListSettled(held["state"])
    rows = store.steps(context.state, list_id)
    store.skip(context.state, list_id, skip)
    left_out = {one["n"] for one in rows if one["state"] == store.SKIPPED} - set(skip)
    failed = {one["n"] for one in rows if one["state"] == store.FAILED}
    named = set(again) if again is not None else failed
    reopened = store.reopen(context.state, list_id, named | (left_out if named or skip else set()))
    old = held["pressed_at"] and _too_old(context, held["pressed_at"])
    rows = store.steps(context.state, list_id)
    ready = [one for one in rows if one["state"] == store.READY]
    if not ready:
        raise ListSettled(held["state"])
    by = {"by": acting.person(None), "how": "pressed", "channel": channel}
    second = step_cards.second_press(context)
    pressed = [one for one in ready if one["pressed"] or one["n"] in reopened]
    fine = [
        one["n"]
        for one in pressed
        if not old and step_cards.of_class(one["shown"], second) == step_cards.PLAIN and _may(one)
    ]
    kept = [one["n"] for one in ready if one["pressed"] and not old and _may(one)]
    store.unpress(context.state, list_id, [one["n"] for one in ready if one["n"] not in kept])
    if not fine and not kept:
        store.settle(context.state, list_id, store.WAITING)
        _ask_again(context, list_id)
        return told(context, list_id)
    if not store.press(context.state, list_id, {*fine, *kept}, by, acting.sign_in(context)):
        raise ListSettled(held["state"])
    advance(context, list_id, here=True)
    return told(context, list_id)


def _may(one: Mapping[str, Any]) -> bool:
    level = int(one["shown"].get("level") or 0)
    return level < agent_actions.REACH or approvals.may_press({"level": level})


def _too_old(context: ServiceContext, pressed_at: str) -> bool:
    hours = float(agent_settings.rules(context).approval_hours)
    return datetime.fromisoformat(pressed_at) < datetime.now(UTC) - timedelta(hours=hours)


def undo_all(context: ServiceContext, list_id: str, channel: str = "api") -> dict[str, Any]:
    held = _mine(context, list_id)
    if held["state"] == store.WORKING:
        raise ListSettled(held["state"])
    back, cannot = [], []
    for one in reversed(store.steps(context.state, list_id)):
        if one["state"] not in (store.DONE, store.FOLLOWING, store.FAILED):
            continue
        title = str(one["shown"]["title"])
        if not one["step_id"] or not (one["result"] or {}).get("can_undo"):
            if one["state"] == store.DONE and one["said"]["do"] not in words.READS:
                cannot.append({"n": one["n"], "title": title, "why": "It can't be undone."})
            continue
        try:
            agent_sessions.undo(context, one["step_id"], channel)
        except (ServiceError, PermissionDenied) as exc:
            cannot.append({"n": one["n"], "title": title, "why": in_words(exc)})
        else:
            store.undone(context.state, list_id, one["n"])
            back.append({"n": one["n"], "title": title})
    said = f"{len(back)} {'step is' if len(back) == 1 else 'steps are'} undone."
    if cannot:
        named = "; ".join(f"{one['title']} ({one['why'].rstrip('.').lower()})" for one in cannot)
        said += f" Not undone: {named}."
    return {**told(context, list_id), "undone": back, "not_undone": cannot, "says": said}


def fix(context: ServiceContext, list_id: str, n: int, values: Mapping[str, Any]) -> dict[str, Any]:
    held = _mine(context, list_id)
    rows = store.steps(context.state, list_id)
    if held["state"] not in (store.WAITING, store.ENDED) or any(one["pressed"] for one in rows):
        raise ListSettled(held["state"])
    if n not in {one["n"] for one in rows}:
        raise InvalidRequest(f"There is no step {n}.")
    steps = []
    for one in rows:
        said = _said(one)
        if one["n"] != n and one["action"]:
            given = {key: value for key, value in one["action"].items() if key != "do"}
            said = Step(said.do, given, said.after, said.goes_on, settled=True)
        if one["n"] == n:
            changed = {**said.values, **{str(k): v for k, v in dict(values).items()}}
            said = Step(said.do, changed, said.after, said.goes_on)
        steps.append(said)
    scope = _scope(context, held)
    with agent_session.bound(held["session_id"]), kb_scope.bound(scope.here):
        made = step_cards.prepare(
            context,
            steps,
            scope,
            held["session_id"],
            named=held["title"].rpartition(": ")[0],
            set_id=held["set_id"],
            set_version=held["set_version"],
            page=held["page"],
        )
    decline(context, list_id)
    return told(context, made["list"])


def watch(context: ServiceContext, list_id: str) -> None:
    global _THREAD
    with _WAKER:
        _WATCHED[list_id] = (context, copy_context())
        if _THREAD is None or not _THREAD.is_alive():
            _THREAD = threading.Thread(target=_wake, name="pheasant-agent-lists", daemon=True)
            _THREAD.start()


def pick_up(context: ServiceContext) -> int:
    found = store.working(context.state)
    for list_id, workspace in found:
        with workspace_scope.bind(workspace or None), workspace_scope.system():
            watch(context, list_id)
    return len(found)


def _wake() -> None:
    global _THREAD
    idle, going = threading.Event(), {}
    with ThreadPoolExecutor(WORKERS, thread_name_prefix="pheasant-agent-list") as pool:
        while True:
            idle.wait(LOOK_SECONDS)
            with _WAKER:
                held = dict(_WATCHED)
                if not held:
                    _THREAD = None
                    return
            going = {name: work for name, work in going.items() if not work.done()}
            for list_id, (context, within) in held.items():
                if list_id not in going:
                    work = pool.submit(within.copy().run, _again, context, list_id)
                    going[list_id] = work


def _again(context: ServiceContext, list_id: str) -> None:
    try:
        held = store.by_id(context.state, list_id)
        if held is not None and held["state"] == store.WORKING:
            advance(context, list_id)
            held = store.by_id(context.state, list_id)
        if held is None or held["state"] != store.WORKING:
            _unwatch(list_id)
    except Exception:  # noqa: BLE001 - the next round tries again, up to a limit
        logger.warning("agent list %s could not go on", list_id, exc_info=True)
        _MISSED[list_id] = _MISSED.get(list_id, 0) + 1
        if _MISSED[list_id] >= MOST_MISSED:
            _unwatch(list_id)


def _unwatch(list_id: str) -> None:
    with _WAKER:
        _WATCHED.pop(list_id, None)
        _MISSED.pop(list_id, None)
