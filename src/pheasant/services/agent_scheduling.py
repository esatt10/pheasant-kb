from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.assistant import schedule_words
from pheasant.registry.kb_names import owner_of
from pheasant.services import kb_scope, manage_hear, schedules


def schedule(talk: Any, text: str) -> None:
    from pheasant.services import agent_talk

    text, workspace = _FOR_ALL.subn("", text, count=1)
    named = _named(talk, text)
    if not named and not agent_talk.where(talk, text):
        return
    kb_id = named or talk.scope.here
    with kb_scope.bound(kb_id):
        _told(talk, text, kb_id, workspace)


_FOR_ALL = re.compile(
    r"^\s*(?:for the (?:whole )?workspace|as a workspace (?:schedule|task))\s*[,:]?\s+", re.I
)


def _named(talk: Any, text: str) -> str:
    if not talk.scope.across:
        return ""
    found = schedule_words.read(text, talk.say.tz, datetime.now(UTC))
    heard = manage_hear.hear(talk.context, found.task, talk.scope) if found else None
    if heard is None or heard.action is None:
        return ""
    source = str(heard.action.get("source") or "")
    if source:
        return owner_of(source, talk.context.config.knowledge_base_id)
    return str(heard.action.get("knowledge_base") or "")


def _told(talk: Any, text: str, kb_id: str, workspace: bool) -> None:
    say = talk.say
    ask = schedules.Ask(
        text,
        tz=say.tz,
        sources=say.sources,
        principal=say.principal,
        workspace=workspace,
        page=talk.page,
    )
    card = schedules.create(talk.context, ask)["card"]
    here = talk.scope.tag(kb_id)
    if say.by_agent:
        given = {"confirm": card["confirm"], "steps": tuple(card["steps"]), "agent": "your agent"}
        held = schedules.create(talk.context, replace(ask, **given))["schedule"]
        talk.text(f"Proposed: {held['task']}. {held['when']}. It starts once you save it.")
        talk.parts.append({"type": "link", "label": "Save it on Scheduled", "to": "/schedules"})
        return
    talk.parts.append(
        {"type": "card", "ask": text, "card": card, "workspace": bool(workspace), **here}
    )


def own_times(talk: Any, text: str) -> bool:
    from pheasant.services import agent_talk

    managed = words.read(text)
    if managed is None or managed.do != words.SCHEDULE:
        return False
    heard = manage_hear.hear(talk.context, text, talk.scope)
    if heard is None or heard.action is None:
        return False
    agent_talk.manage(talk, heard, text)
    return True
