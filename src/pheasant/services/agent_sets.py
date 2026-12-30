from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pheasant.services import agent_session
from pheasant.services.agent_act import (
    ANY,
    ARTIFACTS,
    USE,
    YES,
    Take,
    Values,
    act,
    back,
    text,
)
from pheasant.services.errors import InvalidRequest

AREA = "Sets"


def _id(action: Values) -> str:
    return str(action.get("id") or action["set"])


def _set(away: bool = False) -> Any:
    def find(context: Any, _kb: str, value: Any) -> dict[str, Any]:
        from pheasant.services import action_sets

        held = action_sets._own_set(context, str(value), away)
        return {
            "_settled": {"set": held["name"], "id": held["id"], "version": int(held["version"])}
        }

    return find


def _named(away: bool = False) -> Take:
    return text("set", "the set", find=_set(away), holds=("id", "version"), label="Set")


def _list(context: Any, _kb: str, value: Any) -> dict[str, Any]:
    from pheasant.persistence import step_lists
    from pheasant.services import approvals

    names = approvals._names(context)
    session = agent_session.current() or ""
    held = (
        step_lists.latest(context.state, session, names)
        if value == "last"
        else step_lists.get(context.state, str(value), names)
    )
    if held is None:
        raise InvalidRequest("There are no steps here to keep yet. Do something first.")
    return {"_settled": {"list": held["id"]}}


def _lines(context: Any, steps: list[Mapping[str, Any]]) -> list[tuple[str, str]]:
    from pheasant.services import action_sets, step_blanks

    told = zip(steps, step_blanks.known_steps([dict(one) for one in steps]), strict=True)
    rows = [action_sets._step_shown(n, *one) for n, one in enumerate(told, 1)]
    return [
        (
            f"Step {one['n']}",
            ". ".join(filter(None, (one["does"], ", ".join(w["value"] for w in one["with"])))),
        )
        for one in rows
    ]


def _look_save(context: Any, _kb: str, action: Values) -> Values:
    from pheasant.services import action_sets

    steps, _tab = action_sets.steps_in(context, action["list"])
    return {"rows": _lines(context, steps), "state": steps}


def _save(context: Any, _kb: str, action: Values) -> Values:
    from pheasant.services import action_sets

    told = action_sets.from_list(context, action["list"], action["name"], action.get("about") or "")
    return {
        "says": f"{told['name']} is saved. Run it by its name, here or on the page it fits.",
        "result": {"set": told["id"]},
    }


def _save_back(context: Any, kb_id: str, action: Values) -> Values:
    return back("sets.put_away", "set")(context, kb_id, {"set": action["name"]})


def _edit(context: Any, _kb: str, action: Values) -> str:
    from pheasant.services import action_sets

    steps = action.get("steps")
    if steps is not None and not isinstance(steps, list):
        raise InvalidRequest("Give the steps as a list.")
    told = action_sets.edit(
        context,
        _id(action),
        version=action.get("version"),
        name=action.get("name"),
        about=action.get("about"),
        steps=steps,
        on_card=action.get("on_card"),
    )
    return f"{told['name']} is changed. The version before is kept."


def _edit_back(context: Any, kb_id: str, action: Values) -> Values:
    from pheasant.services import action_sets

    held = action_sets.find(context, _id(action))
    old = {"name": held["name"], "about": held["about"], "steps": held["steps"]}
    return {"do": "sets.edit", "knowledge_base": kb_id, "set": _id(action), **old}


def _share(context: Any, kb_id: str, action: Values) -> str:
    from pheasant.services import action_sets

    told = action_sets.share(context, _id(action), kb_id if action["shared"] else None)
    if not action["shared"]:
        return f"{told['name']} is yours alone again."
    return f"Everyone who can open {kb_id} can run {told['name']}, with their own rights."


def _share_back(context: Any, kb_id: str, action: Values) -> Values:
    return back("sets.share", "set", "id", shared=not action["shared"])(context, kb_id, action)


def _away(away: bool) -> Any:
    def run(context: Any, _kb: str, action: Values) -> str:
        from pheasant.services import action_sets

        does = action_sets.put_away if away else action_sets.bring_back
        told = does(context, _id(action))
        return f"{told['name']} is {'put away' if away else 'back'}."

    return run


ACTIONS = (
    act(
        "sets.save",
        "Keep the last steps as a set that runs by its name.",
        "Keep these steps as {name}",
        "Keep them",
        _save,
        text("name", "a name"),
        text("about", "one line on what it is for", needed=False),
        Take("list", "the steps", find=_list, default="last", needed=False, label="From"),
        area=AREA,
        level=3,
        right=USE,
        undo="Put it away",
        example="Save that as Refresh an account",
        covers=("POST /agent/sets",),
        after="Only you see it, until you share it",
        whole=True,
        schedulable=False,
        look=_look_save,
        returns=_save_back,
    ),
    act(
        "sets.edit",
        "Change a set of steps: its name, what it is for or its steps.",
        "Change the set {set}",
        "Change it",
        _edit,
        _named(),
        text("name", "the new name", needed=False),
        text("about", "one line on what it is for", needed=False),
        Take("steps", "all its steps, each with do and its fields", ANY, needed=False),
        Take("on_card", "whether your own agent address offers it", YES, needed=False),
        area=AREA,
        level=3,
        right=USE,
        undo="Put the version before back",
        example="Rename the set Refresh an account to Monday refresh",
        covers=("PUT /agent/sets/{set_id}", "action_sets"),
        whole=True,
        schedulable=False,
        returns=_edit_back,
    ),
    act(
        "sets.share",
        "Let everyone who can open a knowledge base run a set, or keep it to yourself again.",
        "Share the set {set}",
        "Do it",
        _share,
        _named(),
        Take("shared", "whether it is shared", YES, label="Shared"),
        area=AREA,
        level=4,
        right=ARTIFACTS,
        undo="Keep it to yourself again",
        example="Share the set Refresh an account",
        covers=("POST /agent/sets/{set_id}/share",),
        after="They run it with their own rights, never with yours",
        schedulable=False,
        returns=_share_back,
    ),
    act(
        "sets.put_away",
        "Put a set of steps away. It can be brought back.",
        "Put the set {set} away",
        "Put away",
        _away(True),
        _named(),
        area=AREA,
        level=3,
        right=USE,
        undo="Bring it back",
        example="Put the set Refresh an account away",
        covers=("DELETE /agent/sets/{set_id}",),
        whole=True,
        schedulable=False,
        returns=back("sets.bring_back", "set", "id"),
    ),
    act(
        "sets.bring_back",
        "Bring back a set of steps that was put away.",
        "Bring the set {set} back",
        "Bring back",
        _away(False),
        _named(True),
        area=AREA,
        level=3,
        right=USE,
        undo="Put it away",
        example="Bring back the set Refresh an account",
        covers=("POST /agent/sets/{set_id}/bring-back",),
        whole=True,
        schedulable=False,
        returns=back("sets.put_away", "set", "id"),
    ),
)
