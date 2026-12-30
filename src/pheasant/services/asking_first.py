from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

from pheasant.assistant import manage_words as words
from pheasant.security import workers
from pheasant.services import (
    ServiceContext,
    acting,
    agent_gate,
    agent_scope,
    agent_sessions,
    agent_settings,
    approvals,
    deleting,
)
from pheasant.services.errors import DocumentNotFound, PersonNeeded
from pheasant.telemetry.usage import current_channel

A2A = "a2a"
ONE_BY_ONE = ("mem-", "evaluation:", "tuning:", "baseline:")


def needed(context: ServiceContext, channel: str) -> bool:
    if approvals.by_a_person() or workers.is_by_hand():
        return False
    if current_channel() == A2A:
        return True
    rules = agent_settings.rules(context)
    return not (rules.tools_delete_at_once if channel == "mcp" else rules.keys_delete_at_once)


def person_only(context: ServiceContext, channel: str) -> None:
    if needed(context, channel):
        raise PersonNeeded()


def _session(who: str, channel: str) -> str:
    day = datetime.now(UTC).date().isoformat()
    mark = hashlib.sha256(f"{who}|{channel}|{day}".encode()).hexdigest()[:24]
    return f"{channel}-{day}-{mark}"


def _instead(
    context: ServiceContext, action: dict[str, Any], channel: str, always: bool = False
) -> dict[str, Any] | None:
    from pheasant.services import manage_talk

    by_tool = not (approvals.by_a_person() or workers.is_by_hand())
    if not (always and by_tool) and not needed(context, channel):
        return None
    channel = A2A if current_channel() == A2A else channel
    who = acting.person(None)
    scope = agent_scope.resolve(context, agent_scope.WORKSPACE)
    held = agent_sessions.open_for(context, _session(who, channel), agent_sessions.AGENT, channel)
    with agent_gate.step(
        context,
        held["id"],
        who,
        agent_gate.ASK,
        "ask",
        level=2,
        kb_id=action.get("knowledge_base"),
        inputs=action,
        trigger="tool",
    ) as step:
        shown = manage_talk.part(context, action, scope, True, (), held["id"])
        step.result = {"approval": shown["approval"], "title": shown["title"]}
        step.replied = shown["title"]
    agent_sessions.titled(context, held["id"], f"Asked over {channel}: {shown['title']}")
    told = approvals.read(context, shown["approval"])
    return {
        "status": "waiting_for_approval",
        "says": f"{shown['title']} waits for you. Nothing is done before a signed-in person "
        f"opens {shown['link']} and presses {shown['confirm']}.",
        "approval": shown["approval"],
        "link": shown["link"],
        "expires_at": told["expires_at"],
        "title": shown["title"],
        "total": told["total"],
    }


def action(
    context: ServiceContext, does: dict[str, Any], channel: str = "mcp"
) -> dict[str, Any] | None:
    return _instead(context, does, channel, always=True)


def source(context: ServiceContext, name: str, channel: str = "mcp") -> dict[str, Any] | None:
    return _instead(context, {"do": words.REMOVE_SOURCE, "source": name}, channel)


def base(context: ServiceContext, kb_id: str, channel: str = "mcp") -> dict[str, Any] | None:
    return _instead(context, {"do": words.REMOVE, "knowledge_base": kb_id}, channel)


def documents(context: ServiceContext, request: Any, channel: str = "mcp") -> dict | None:
    if not needed(context, channel):
        return None
    from pheasant.services import archive, kb_scope, scope

    kb_id = context.knowledge_base(request.knowledge_base)
    rows = list(archive._folder_rows(context, request).values())
    for name in scope.names(request.documents):
        found = scope.named(context, name, source_name=request.source_name)
        found = kb_scope.visible_rows(context, kb_id, found, key="source_id")
        if not found:
            raise DocumentNotFound(f"{name} (no document by that name to remove)")
        rows += found
    named = list(dict.fromkeys(f"{row['source_id']}/{row['relative_path']}" for row in rows))
    action = {"do": words.REMOVE_DOCUMENT, "knowledge_base": kb_id, "documents": named}
    return _instead(context, action, channel)


def saved(
    context: ServiceContext, kb_id: str, ids: list[str], channel: str = "mcp"
) -> dict[str, Any] | None:
    if any(str(one).startswith(ONE_BY_ONE) for one in ids):
        return None
    action = {
        "do": words.DELETE_MANY,
        "what": deleting.SAVED,
        "knowledge_base": kb_id,
        "names": ids,
    }
    return _instead(context, action, channel)
