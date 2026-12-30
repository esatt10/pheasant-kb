from __future__ import annotations

import json
from difflib import get_close_matches
from typing import Any

from pheasant.extensions import ChatAction, installed_extensions
from pheasant.services import ServiceContext, agent_act, agent_parity
from pheasant.services.errors import CommandRefused, InvalidRequest

RUN = "command.run"
MOST_BYTES = 2_000_000
MOST_SHOWN = 1_200
NOTHING = (None, "", [], {}, False)
VERBS: dict[str, frozenset[str]] = {
    name: frozenset(verbs.split())
    for name, verbs in {
        "action_sets": "list read run save edit put_away bring_back",
        "admin_settings": "find needs",
        "agent_session": "list costs read settings step actions defaults set_settings approvals "
        "approval workspace_agent held bring_back export",
        "agents": "status tasks",
        "ai_history": "rename join split move confirm undo pause resume forget",
        "conflicts": "list",
        "live_sources": "list describe test keep",
        "manage_knowledge_base": "describe removal_impact archive restore cancel_removal members "
        "access versions check remove remove_now",
        "manage_media": "status retry mark_sponsor unmark_sponsor source settings found add_found "
        "dismiss_found note",
        "manage_wiki": "status measures held publish turn_down edit undo pin unpin drop keep note "
        "estimate pause resume remove restore export",
        "offboarding": "list",
        "region_upkeep": "preview held restore",
        "stewardship": "document source suggestions",
        "workspaces": "current list describe",
    }.items()
}
ONLY_LOOKS_WHEN_BARE = frozenset(
    {"configure_answer_reuse", "configure_web_research", "set_guard_policy"}
)
OWN_CARD = frozenset({"archive_documents", "delete_artifact", "delete_artifacts", "remove_source"})
OWN_RECORDS = frozenset({"user", "session"})
AT_ONCE = (
    agent_parity.ASKS,
    agent_parity.WIRE,
    agent_parity.DRAWING,
    agent_parity.MEASURE,
    agent_parity.OWN_LIMIT,
    agent_parity.FILE,
)
PERSON = "holds a key or password, so it is not taken here. A signed-in person types it in the app."


def _kept() -> dict[str, str]:
    kept = agent_parity.stays()
    for one in installed_extensions():
        kept.update(one.person_only)
    return kept


def _level(name: str) -> int | None:
    from pheasant.services import agent_actions

    levels = [one.level for one in agent_actions.every().values() if name in one.covers]
    added = [action for one in installed_extensions() for action in one.chat_actions]
    if any(action.cost and name in action.covers for action in added):
        levels.append(agent_actions.REACH)
    return max(levels) if levels else None


def _verb(tool: dict[str, Any], given: dict[str, Any]) -> str:
    held = given.get("action")
    if held is None:
        held = (tool["schema"]["properties"].get("action") or {}).get("default")
    return str(held or "").strip()


def _deletes_one_by_one(given: dict[str, Any]) -> bool:
    from pheasant.services.asking_first import ONE_BY_ONE

    named = [given.get("artifact_id"), *(given.get("ids") or [])]
    return any(str(one).startswith(ONE_BY_ONE) for one in named if one)


def waits(tool: dict[str, Any], given: dict[str, Any]) -> bool:
    from pheasant.services import agent_actions

    name = tool["name"]
    if tool["reads"]:
        return False
    if name in VERBS:
        verb = _verb(tool, given)
        return bool(verb) and verb not in VERBS[name]
    if name in ONLY_LOOKS_WHEN_BARE:
        return any(value is not None for key, value in given.items() if key != "knowledge_base")
    if name in OWN_CARD:
        return _deletes_one_by_one(given)
    if tool["removes"]:
        return True
    if name == "record_artifact":
        return str(given.get("scope") or "user") not in OWN_RECORDS or bool(given.get("supersedes"))
    if name == "create_knowledge_base":
        return given.get("copy_from") not in NOTHING
    if name == "edit_source_urls":
        return given.get("remove") not in NOTHING
    if name in ("open_pack", "update_schedule"):
        return True
    if name == "create_schedule" or _kept().get(name) in AT_ONCE:
        return False
    level = _level(name)
    return level is None or level >= agent_actions.REACH


def _when(tool: dict[str, Any]) -> str:
    name = tool["name"]
    if tool["reads"]:
        return "at once"
    if name in OWN_CARD:
        return "after your approval"
    if name in VERBS:
        return f"at once for {', '.join(sorted(VERBS[name]))}; the rest after your approval"
    if name in ONLY_LOOKS_WHEN_BARE:
        return "at once to look; a change after your approval"
    if name == "record_artifact":
        return "at once for your own; the rest after your approval"
    if name == "create_knowledge_base":
        return "at once; a copy after your approval"
    if name == "edit_source_urls":
        return "at once to add; removing after your approval"
    return "after your approval" if waits(tool, {}) else "at once"


def _runner(context: ServiceContext) -> Any:
    if context.commands is None:
        raise CommandRefused("Commands are not offered here. Say what you want in words instead.")
    return context.commands


def _offered(context: ServiceContext) -> dict[str, dict[str, Any]]:
    kept = _kept()
    return {
        one["name"]: one
        for one in _runner(context).listed()
        if kept.get(one["name"]) != agent_parity.SECRET
    }


def _named(context: ServiceContext, said: Any) -> dict[str, Any]:
    name = str(said or "").strip().replace("-", "_")
    if _kept().get(name) == agent_parity.SECRET:
        raise CommandRefused(f"{name} {PERSON}")
    held = _offered(context)
    if name not in held:
        near = get_close_matches(name, held, 4, 0.55)
        more = f" Did you mean {', '.join(near)}?" if near else ""
        raise CommandRefused(
            f'There is no command {name or "without a name"} for you.{more} Send {{"commands": '
            f'"a word"}} to find one.'
        )
    return held[name]


def listing(context: ServiceContext, about: Any) -> dict[str, Any]:
    words = about.replace("-", "_").lower().split() if isinstance(about, str) else []
    held = _offered(context)
    if len(words) == 1 and words[0] in held:
        one = held[words[0]]
        found = [{"name": one["name"], "says": one["says"], "input": one["schema"]}]
        found[0]["runs"] = _when(one)
    else:
        found = [
            {
                "name": one["name"],
                "says": one["says"].strip().split("\n\n")[0].replace("\n", " ")[:240],
                "runs": _when(one),
            }
            for one in held.values()
            if all(word in f"{one['name']} {one['says']}".lower() for word in words)
        ]
    count = "1 command" if len(found) == 1 else f"{len(found)} commands"
    says = f"{count} you may run."
    if len(found) == 1:
        says = f"{found[0]['name']} runs {found[0]['runs']}. {found[0]['says']}"
    elif found:
        says += " Send the name of one in commands to see what it takes."
    return {"text": says, "commands": found}


def _given(tool: dict[str, Any], asked: dict[str, Any]) -> dict[str, Any]:
    given = asked.get("arguments")
    if given is None:
        given = {}
    if not isinstance(given, dict):
        raise InvalidRequest("arguments is an object of names and values")
    fields = tool["schema"]["properties"]
    if extra := sorted(set(given) - set(fields)):
        takes = ", ".join(fields) or "nothing"
        raise InvalidRequest(f"{tool['name']} does not take {', '.join(extra)}. It takes: {takes}.")
    if asked.get("knowledge_base") and "knowledge_base" in fields:
        given = {"knowledge_base": asked["knowledge_base"], **given}
    missing = [one for one in tool["schema"].get("required") or () if one not in given]
    if missing:
        raise InvalidRequest(f"{tool['name']} also needs {', '.join(missing)}.")
    return dict(given)


def _held(context: ServiceContext, name: str, given: dict[str, Any]) -> dict[str, Any]:
    from pheasant.services import asking_first

    place = context.knowledge_base(str(given.get("knowledge_base") or "") or None)
    does = {"do": RUN, "knowledge_base": place, "command": name, "arguments": given}
    told = asking_first.action(context, does, "a2a")
    if told is None:
        raise CommandRefused("This waits for a signed-in person, who does it in the app.")
    return told


def _is_waiting(told: Any) -> bool:
    if not isinstance(told, dict):
        return False
    run = told.get("state") == "waiting" and told.get("approval") and told.get("link")
    return bool(run) or told.get("status") == "waiting_for_approval"


def run(context: ServiceContext, asked: dict[str, Any]) -> dict[str, Any]:
    tool = _named(context, asked.get("command"))
    name, given = tool["name"], _given(tool, asked)
    if waits(tool, given):
        result = _held(context, name, given)
    else:
        result = _runner(context).run(name, given)
    asks = next((one for one in (result, *result.values()) if _is_waiting(one)), None)
    if asks is not None:
        part = {key: asks.get(key) for key in ("approval", "link")}
        part["title"] = asks.get("title") or name.replace("_", " ").capitalize()
        return {"text": f"{part['title']} waits for you.", "command": name, "parts": [part]}
    if len(json.dumps(result, default=str).encode()) > MOST_BYTES:
        raise CommandRefused(
            f"The result of {name} is too large to send here. Ask for a smaller part of it."
        )
    says = result.get("says") or result.get("answer")
    return {
        "text": says if isinstance(says, str) and says else f"{name} is done.",
        "command": name,
        "result": result,
    }


def _settle(_context: Any, _kb: str, values: Any) -> dict[str, Any]:
    return {"command": str(values["command"]), "arguments": dict(values.get("arguments") or {})}


def _shown(value: Any) -> str:
    said = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return said if len(said) <= MOST_SHOWN else f"{said[:MOST_SHOWN]}…"


def _card(context: Any, _kb: str, action: Any) -> dict[str, Any]:
    tool = _named(context, action["command"])
    rows = [(key, _shown(value)) for key, value in (action.get("arguments") or {}).items()]
    does = tool["says"].strip().split("\n\n")[0].replace("\n", " ")
    long = any(len(value) > MOST_SHOWN for _key, value in rows)
    return {
        "title": f"Run {tool['name']}",
        "confirm": "Run it",
        "rows": [("What it does", does), *rows],
        "warnings": [
            "Your own agent asked for this over A2A.",
            *(["A long value is cut here."] if long else []),
        ],
        "danger": True,
    }


def _run(context: Any, _kb: str, action: Any) -> str:
    tool = _named(context, action["command"])
    result = _runner(context).run(tool["name"], dict(action.get("arguments") or {}))
    says = result.get("says")
    return says if isinstance(says, str) and says else f"{tool['name']} is done."


HELD = ChatAction(
    RUN,
    "Run one exact command that an agent asked for.",
    ("command", "arguments"),
    "command, arguments",
    _settle,
    _card,
    _run,
    level=5,
    right=agent_act.USE,
    undo="No undo here; use the matching command.",
    example="",
    area="Agent",
    plain=False,
    whole=True,
    schedulable=False,
)
