from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from pheasant.services.agent_act import (
    LIST,
    USE,
    YES,
    Take,
    Values,
    act,
    back,
    pick,
    text,
)
from pheasant.services.errors import InvalidRequest

COMBINED, SCHEDULES = "Combined", "Schedules"


def _task(context: Any, _kb: str, value: Any) -> dict[str, Any]:
    from pheasant.services import schedules

    rows = schedules.listing(context)["schedules"]
    held = pick(rows, value, "scheduled task", "task", "id")
    return {
        "_settled": {
            "task": held["task"],
            "id": held["id"],
            "version": held["version"],
            "was": held["state"],
        }
    }


def _task_do(action: str, says: str) -> Callable[[Any, str, Values], str]:
    def run(context: Any, _kb: str, given: Values) -> str:
        from pheasant.services import schedules

        if action == "delete":
            schedules.delete(context, given["id"])
        elif action == "run":
            schedules.run_now(context, given["id"])
        else:
            held = _task(context, "", given["id"])["_settled"]
            schedules.update(context, given["id"], int(held["version"]), action=action)
        return says.format(given["task"])

    return run


def _virtual(context: Any, name: str) -> dict[str, Any]:
    from pheasant.services import virtual_kbs

    held = virtual_kbs.find(context, name)
    if held is None:
        raise InvalidRequest(
            f"{name} is not a combined knowledge base of yours. Only those can be changed this way."
        )
    return held


def _combined(context: Any, _kb: str, value: Any) -> str:
    from pheasant.services import virtual_kbs

    return str(pick(virtual_kbs.mine(context), value, "combined knowledge base", "id")["id"])


def _plan(context: Any, make: Callable[[Any, Any], str]) -> dict[str, Any]:
    from pheasant.services import fluid

    try:
        service, actor = fluid.builder_context(context)
        plan = make(service, actor)
        return service.apply(actor, plan, service.preview(actor, plan)["token"])
    except ValueError as exc:
        raise InvalidRequest(f"That could not be done: {exc}") from exc


def _union(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import virtual_kbs

    held = _virtual(context, action["combined"])
    reads = list(dict.fromkeys([*held["origins"], *action["bases"]]))
    built = {one["id"] for one in virtual_kbs.mine(context)}
    items = [
        {"type": "ref", "id": one} if one in built else {"type": "leaf", "kb": one} for one in reads
    ]
    name = held["id"]
    _plan(
        context,
        lambda service, actor: service.plan(
            actor,
            {name: {"type": "union", "items": items}},
            {name: held["revision"]},
            uuid.uuid4().hex,
        ),
    )
    return f"{name} now reads {virtual_kbs.listed(reads)}."


def _split(context: Any, _kb: str, action: Values) -> str:
    held = _virtual(context, action["combined"])
    _plan(
        context,
        lambda service, actor: service.plan_split(
            actor,
            held["id"],
            action["name"],
            action["source"],
            action["folder"],
            bool(action.get("move")),
            held["revision"],
            0,
            uuid.uuid4().hex,
        ),
    )
    return f"{action['folder']} is now the combined knowledge base {action['name']}."


def _drop_combined(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import virtual_kbs

    return f"{virtual_kbs.remove(context, action['combined'])['name']} is removed."


_TASK = text("task", "which scheduled task", find=_task, holds=("id", "version", "was"))
_COMBINED = text("combined", "the combined knowledge base", find=_combined)

ACTIONS = (
    act(
        "schedules.pause",
        "Pause a scheduled task.",
        "Pause {task}",
        "Pause it",
        _task_do("pause", "{} is paused."),
        _TASK,
        area=SCHEDULES,
        level=3,
        right=USE,
        undo="Resume it on the Scheduled page",
        example="Pause the Monday digest",
        covers=("PUT /schedules/{schedule_id}",),
        whole=True,
        schedulable=False,
        returns=back("schedules.resume", "task", "id"),
    ),
    act(
        "schedules.resume",
        "Go on with a paused scheduled task.",
        "Resume {task}",
        "Resume it",
        _task_do("resume", "{} runs again."),
        _TASK,
        area=SCHEDULES,
        level=4,
        right=USE,
        undo="Pause it",
        example="Resume the Monday digest",
        covers=(),
        whole=True,
        schedulable=False,
        returns=back("schedules.pause", "task", "id"),
    ),
    act(
        "schedules.run",
        "Run a scheduled task now.",
        "Run {task} now",
        "Run it",
        _task_do("run", "{} is running now."),
        _TASK,
        area=SCHEDULES,
        level=3,
        right=USE,
        undo="Stop the run",
        example="Run the Monday digest now",
        covers=("POST /schedules/{schedule_id}/run", "run_schedule"),
        cost="The cost of one run",
        whole=True,
        schedulable=False,
    ),
    act(
        "schedules.delete",
        "Delete a scheduled task.",
        "Delete {task}",
        "Delete it",
        _task_do("delete", "{} is deleted."),
        _TASK,
        area=SCHEDULES,
        level=5,
        right=USE,
        undo="No undo: say the task again to have it back",
        example="Delete the Monday digest",
        covers=("DELETE /schedules/{schedule_id}",),
        whole=True,
        schedulable=False,
    ),
    act(
        "combined.add",
        "Let a combined knowledge base read more knowledge bases.",
        "Let {combined} read {bases} too",
        "Add them",
        _union,
        _COMBINED,
        Take("bases", "the knowledge bases to add", LIST, label="Also reads"),
        area=COMBINED,
        level=3,
        right=USE,
        undo="Remove it from the combined one in Builder",
        example="Let launch-all read handbook too",
        covers=(
            "POST /scope-plans",
            "POST /scope-plans/union",
            "POST /scope-plans/{plan_id}/apply",
            "apply_composition",
        ),
        whole=True,
    ),
    act(
        "combined.split",
        "Make a folder of a combined knowledge base its own combined one.",
        "Split {folder} out of {combined}",
        "Split it",
        _split,
        _COMBINED,
        text("source", "the source that holds the folder"),
        text("folder", "the folder"),
        text("name", "a name for the new one"),
        Take("move", "whether it leaves the first one", YES, needed=False, label="Moves out"),
        area=COMBINED,
        level=3,
        right=USE,
        undo="Undo it in Builder",
        example="Split the folder prices of launch-all into a combined one called prices",
        covers=("POST /scope-plans/split",),
        whole=True,
    ),
    act(
        "combined.remove",
        "Remove a combined knowledge base. What it reads stays.",
        "Remove {combined}",
        "Remove it",
        _drop_combined,
        _COMBINED,
        area=COMBINED,
        level=5,
        right=USE,
        undo="No undo: combine them again",
        example="Remove the combined knowledge base launch-all",
        covers=("DELETE /builder/models/{model_id}",),
        whole=True,
    ),
)
