from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.assistant import request_reader
from pheasant.persistence import workspace_scope
from pheasant.security.authorization import allowed, require_permission
from pheasant.security.operations import REGION_HTTP, RegionOperation
from pheasant.services import agent_parity, manage_more

LOOK, PREPARE, CHANGE, REACH, DELETE = 1, 2, 3, 4, 5
LEVELS = {
    LOOK: "Looks things up",
    PREPARE: "Prepares work for you",
    CHANGE: "Changes something you can undo",
    REACH: "Reaches other people or spends more",
    DELETE: "Deletes",
}
RIGHT = "sources.manage"
SOURCES, BASES, DOCUMENTS, WEB = "Sources", "Knowledge bases", "Documents", "Web"


@dataclass(frozen=True)
class Action:
    name: str
    does: str
    area: str
    level: int
    right: str = RIGHT
    undo: str = ""
    example: str = ""
    cost: str = ""
    schedulable: bool = True
    covers: tuple[str, ...] = ()


_KNOWN: dict[str, tuple[str, int, str, str]] = {
    words.KBS: (BASES, LOOK, "", "Show my knowledge bases"),
    words.KB: (BASES, LOOK, "", "What is in Q3 launch?"),
    words.USED: (SOURCES, LOOK, "", "Most used sources"),
    words.SPENT: ("Agent", LOOK, "", "What did the agent cost this week?"),
    words.CREATE: (BASES, CHANGE, "Archive it", "Create a knowledge base called Q3 launch"),
    words.COMBINE: (BASES, CHANGE, "Remove it", "Combine Q3 launch and Handbook into Launch all"),
    words.COPY: (BASES, REACH, "Archive it", "Copy Q3 launch and call it Q4 launch"),
    words.RENAME: (BASES, CHANGE, "Rename it back", "Rename Q3 launch to Autumn launch"),
    words.DESCRIBE: (BASES, CHANGE, "Set the old text", "Describe Q3 launch as launch plans"),
    words.SHOW_TO: (BASES, REACH, "Set it back", "Make Q3 launch visible to its members"),
    words.OWNER: (BASES, REACH, "Set it back", "Make ann@example.com the owner of Q3 launch"),
    words.JOIN: (BASES, REACH, "Take them out", "Let ann@example.com into Q3 launch"),
    words.LEAVE: (BASES, REACH, "Let them in", "Take ann@example.com out of Q3 launch"),
    words.KEEP: (BASES, CHANGE, "Set another time", "Keep Q3 launch for 30 days"),
    words.ARCHIVE: (BASES, CHANGE, "Restore it", "Archive Q3 launch"),
    words.RESTORE: (BASES, CHANGE, "Archive it", "Restore Q3 launch"),
    words.REMOVE: (BASES, DELETE, "Restore it while it is held", "Remove Q3 launch"),
    words.ADD_SOURCE: (SOURCES, CHANGE, "Remove it", "Add https://example.com to Q3 launch"),
    words.ADD_SOURCES: (
        SOURCES,
        CHANGE,
        "Takes out only what it added",
        "Search the internet for three CI guides and add them to Q3 launch",
    ),
    words.COPY_SOURCE: (SOURCES, REACH, "Remove the copy", "Copy handbook to Q3 launch"),
    words.MOVE_SOURCE: (SOURCES, REACH, "Move it back", "Move handbook to Q3 launch"),
    words.REMOVE_SOURCE: (
        SOURCES,
        DELETE,
        "Bring it back while it is held",
        "Remove the source handbook",
    ),
    words.SYNC: (SOURCES, CHANGE, "Stop it", "Sync handbook"),
    words.PAUSE: (SOURCES, CHANGE, "Resume it", "Pause syncing handbook"),
    words.RESUME: (SOURCES, CHANGE, "Pause it", "Resume syncing handbook"),
    words.STOP: (SOURCES, CHANGE, "Sync it", "Stop the sync of handbook"),
    words.SCHEDULE: (SOURCES, CHANGE, "Set the old time", "Sync handbook every 6 hours"),
    words.REMOVE_DOCUMENT: (DOCUMENTS, DELETE, "Bring it back", "Remove old-prices.pdf"),
    words.DELETE_MANY: (
        DOCUMENTS,
        DELETE,
        "Bring them back while they are held",
        "Delete every document in Q3 launch that was never used",
    ),
    words.RESTORE_DOCUMENT: (DOCUMENTS, CHANGE, "Remove it", "Bring back old-prices.pdf"),
}


def every() -> dict[str, Action]:
    found = {}
    for name, (does, _fields) in request_reader.OPERATIONS.items():
        area, level, undo, example = _KNOWN[name]
        right = "knowledge.use" if level == LOOK else RIGHT
        covers = agent_parity.COVERED.get(name, ())
        found[name] = Action(name, does, area, level, right, undo, example, covers=covers)
    for name, offered in manage_more.offered().items():
        found[name] = Action(
            name,
            offered.does,
            offered.area or name.partition(".")[0],
            offered.level,
            offered.right,
            offered.undo,
            offered.example,
            offered.cost,
            offered.schedulable,
            (*offered.covers, *agent_parity.COVERED.get(name, ())),
        )
    return found


def of(name: str) -> Action:
    if name == manage_more.HELD.name:
        held = manage_more.HELD
        return Action(name, held.does, held.area, held.level, held.right, schedulable=False)
    return every().get(name) or Action(name, name, "", DELETE)


def for_operator(name: str) -> bool:
    routes = [tuple(one.split(" ", 1)) for one in of(name).covers if " " in one]
    return bool(routes) and all(one in REGION_HTTP for one in routes)


def require(name: str) -> Action:
    known = of(name)
    require_permission(known.right)
    if workspace_scope.is_company_caller() and for_operator(name):
        raise RegionOperation(known.does.rstrip("."))
    return known


def require_named(action: Any) -> None:
    name = action.get("do") if isinstance(action, dict) else None
    if isinstance(name, str) and name in every():
        require(name)


def by_area() -> dict[str, Any]:
    require_permission("knowledge.use")
    areas: dict[str, list[str]] = {}
    for one in every().values():
        areas.setdefault(one.area, []).append(one.name)
    return {"areas": areas, "more": "Name an area or a word in about to see its actions."}


def _about(one: Action, words: list[str]) -> bool:
    text = f"{one.name} {one.area} {one.does} {one.example}".lower()
    return all(re.search(rf"(?<![a-z]){re.escape(word)}", text) for word in words)


def listing(about: str = "") -> dict[str, Any]:
    from pheasant.services.step_blanks import fields_of

    require_permission("knowledge.use")
    company = workspace_scope.is_company_caller()
    return {
        "levels": [{"level": level, "says": says} for level, says in LEVELS.items()],
        "actions": [
            {
                "name": one.name,
                "does": one.does,
                "area": one.area,
                "level": one.level,
                "right": one.right,
                "allowed": allowed(one.right) and not (company and for_operator(one.name)),
                "undo": one.undo or None,
                "example": one.example or None,
                "cost": one.cost or None,
                "fields": list(fields_of(one.name)),
                "can_be_scheduled": one.schedulable and one.level != LOOK,
            }
            for one in every().values()
            if _about(one, about.lower().split())
        ],
    }
