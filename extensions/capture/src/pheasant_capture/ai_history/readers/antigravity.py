from __future__ import annotations

from typing import Any

from pheasant_capture.ai_history.model import OPEN, Batch, digest
from pheasant_capture.ai_history.readers import hooks

PRODUCT = "antigravity"
READER = "antigravity-hooks/1"


def read(batch: Batch, event: dict[str, Any], hook: dict[str, Any], at: float) -> None:
    from pheasant_capture.trail import _when

    session = str(hook.get("conversationId") or hook.get("session_id") or "").strip()
    if not session:
        batch.unknown["conversationId missing"] = batch.unknown.get("conversationId missing", 0) + 1
        return
    name = str(hook.get("hookEventName") or hook.get("hook_event_name") or "")
    if name == "ConversationGone":
        hooks.read(batch, event, {**hook, "session_id": session}, at)
        return
    root = str(hook.get("rootConversationId") or "")
    child = bool(root) and root != session
    talk = batch.conversation(session)
    talk.group = hooks.group_of(event, str(hook.get("cwd") or ""), "workspace")
    talk.parent = root if child else None
    turn = hook.get("turn")
    turn = turn if isinstance(turn, dict) else {}
    asked = str(turn.get("prompt") or "").strip()
    step = turn.get("step")
    key = f"step:{step}" if step is not None else f"said:{digest(session, asked)[:20]}"
    if name in ("PreInvocation", "Stop") and asked:
        hooks.prompt(talk, {"prompt": asked}, at if name == "PreInvocation" else at - 1.0, key)
    if name == "Stop":
        said = {"model": turn.get("model") or hook.get("modelName")}
        when = _when(turn.get("said_at"), at)
        hooks.reply(talk, said, max(when, at - 60.0), key if asked else OPEN, turn.get("answer"))
    elif name == "PostToolUse":
        given = {**hook, "tool_use_id": hook.get("tool_use_id") or f"step:{hook.get('stepIdx')}"}
        hooks.tool(talk, given, at, OPEN)
