from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.assistant.request_reader import Step
from pheasant.persistence import step_lists as store
from pheasant.security.authorization import PermissionDenied
from pheasant.security.authorization import told as in_words
from pheasant.services import (
    ServiceContext,
    acting,
    agent_actions,
    agent_session,
    agent_sessions,
    agent_settings,
    approvals,
    kb_scope,
    step_cards,
    step_runner,
)
from pheasant.services.errors import (
    InvalidRequest,
    ListSettled,
    ServiceError,
)

DOES = ("press", "decline", "stop", "go_on", "undo", "fix")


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
        return step_runner.press(context, list_id, steps, approval=approval, channel=channel)
    if do == "decline":
        return step_runner.decline(context, list_id)
    if do == "stop":
        return step_runner.stop(context, list_id)
    if do == "go_on":
        return go_on(context, list_id, steps, skip, channel)
    if do == "undo":
        return undo_all(context, list_id, channel)
    if do == "fix":
        if step is None or not values:
            raise InvalidRequest("Say which step and its values.")
        return fix(context, list_id, int(step), values)
    raise InvalidRequest(f"do is one of {', '.join(DOES)}.")


def go_on(
    context: ServiceContext,
    list_id: str,
    again: Iterable[int] | None = None,
    skip: Iterable[int] = (),
    channel: str = "api",
) -> dict[str, Any]:
    held = step_runner._mine(context, list_id)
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
        step_runner._ask_again(context, list_id)
        return step_runner.told(context, list_id)
    if not store.press(context.state, list_id, {*fine, *kept}, by, acting.sign_in(context)):
        raise ListSettled(held["state"])
    step_runner.advance(context, list_id, here=True)
    return step_runner.told(context, list_id)


def _may(one: Mapping[str, Any]) -> bool:
    level = int(one["shown"].get("level") or 0)
    return level < agent_actions.REACH or approvals.may_press({"level": level})


def _too_old(context: ServiceContext, pressed_at: str) -> bool:
    hours = float(agent_settings.rules(context).approval_hours)
    return datetime.fromisoformat(pressed_at) < datetime.now(UTC) - timedelta(hours=hours)


def undo_all(context: ServiceContext, list_id: str, channel: str = "api") -> dict[str, Any]:
    held = step_runner._mine(context, list_id)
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
    return {
        **step_runner.told(context, list_id),
        "undone": back,
        "not_undone": cannot,
        "says": said,
    }


def fix(context: ServiceContext, list_id: str, n: int, values: Mapping[str, Any]) -> dict[str, Any]:
    held = step_runner._mine(context, list_id)
    rows = store.steps(context.state, list_id)
    if held["state"] not in (store.WAITING, store.ENDED) or any(one["pressed"] for one in rows):
        raise ListSettled(held["state"])
    if n not in {one["n"] for one in rows}:
        raise InvalidRequest(f"There is no step {n}.")
    steps = []
    for one in rows:
        said = step_runner._said(one)
        if one["n"] != n and one["action"]:
            given = {key: value for key, value in one["action"].items() if key != "do"}
            said = Step(said.do, given, said.after, said.goes_on, settled=True)
        if one["n"] == n:
            changed = {**said.values, **{str(k): v for k, v in dict(values).items()}}
            said = Step(said.do, changed, said.after, said.goes_on)
        steps.append(said)
    scope = step_runner._scope(context, held)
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
    step_runner.decline(context, list_id)
    return step_runner.told(context, made["list"])
