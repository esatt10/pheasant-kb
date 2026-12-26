from __future__ import annotations

from typing import Any

from pheasant_capture.ai_history.model import Batch, Conversation, Group, ToolCall, Turn
from pheasant_capture.ai_history.readers.exports.files import Export
from pheasant_capture.ai_history.readers.hooks import output_text, touched
from pheasant_capture.trail import _when

PRODUCT = "claude"
READER = "claude-export/1"
FILES = r"(^|/)conversations(-\d+)?\.json$"
PROJECTS = r"(^|/)projects(-\d+)?\.json$|(^|/)projects/[^/]+\.json$"
TALK = {
    "uuid",
    "name",
    "summary",
    "created_at",
    "updated_at",
    "account",
    "chat_messages",
    "project",
    "project_uuid",
    "is_starred",
    "is_temporary",
    "model",
    "settings",
    "current_leaf_message_uuid",
}
MESSAGE = {
    "uuid",
    "text",
    "content",
    "sender",
    "created_at",
    "updated_at",
    "attachments",
    "files",
    "files_v2",
    "parent_message_uuid",
    "index",
    "truncated",
    "stop_reason",
    "model",
}
PARTS = {
    "text",
    "tool_use",
    "tool_result",
    "thinking",
    "redacted_thinking",
    "token_budget",
    "flag",
    "image",
    "document",
    "voice_note",
}


def finds(export: Export) -> bool:
    for member in export.named(FILES)[:1]:
        held = export.json(member)
        return isinstance(held, list) and (not held or "chat_messages" in held[0])
    return False


def projects(export: Export) -> dict[str, Group]:
    out = {}
    for project in export.lists(export.named(PROJECTS)):
        if isinstance(project, dict) and project.get("uuid"):
            text = str(project.get("prompt_template") or "").strip()
            out[str(project["uuid"])] = Group(
                "project",
                str(project["uuid"]),
                str(project.get("name") or "Project"),
                instructions=text or None,
                instructions_name="Project instructions" if text else None,
                shared=project.get("is_private") is False,
            )
    return out


def read(batch: Batch, export: Export) -> None:
    groups = projects(export)
    for talk in export.lists(export.named(FILES)):
        if not isinstance(talk, dict):
            batch.count({"conversation that isn't an object": 1}, ())
            continue
        batch.count(talk, TALK)
        messages = talk.get("chat_messages")
        if not talk.get("uuid") or not isinstance(messages, list):
            batch.count({"conversation without messages": 1}, ())
            continue
        if talk.get("is_temporary"):
            continue
        held = batch.conversation(str(talk["uuid"]))
        held.group = group_of(talk, groups)
        held.title = str(talk.get("name") or "").strip()
        held.title_from_product = bool(held.title)
        conversation(batch, held, talk, messages)


def group_of(talk: dict[str, Any], groups: dict[str, Group]) -> Group:
    given = talk.get("project")
    given = given if isinstance(given, dict) else {}
    native = str(given.get("uuid") or talk.get("project_uuid") or "")
    if not native:
        return Group()
    return groups.get(native) or Group("project", native, str(given.get("name") or "Project"))


def live_path(messages: list[Any], end: Any) -> set[str]:
    parents = {
        str(m.get("uuid")): str(m.get("parent_message_uuid") or "")
        for m in messages
        if isinstance(m, dict)
    }
    if not any(p in parents for p in parents.values()):
        return set()
    at = str(end or next(reversed(parents), ""))
    seen: set[str] = set()
    while at in parents and at not in seen:
        seen.add(at)
        at = parents[at]
    return seen


def conversation(
    batch: Batch, held: Conversation, talk: dict[str, Any], messages: list[Any]
) -> None:
    live = live_path(messages, talk.get("current_leaf_message_uuid"))
    exchange = f"start:{held.native_id}"
    at = _when(talk.get("created_at"), 0.0)
    calls: dict[str, tuple[dict[str, Any], float, str]] = {}
    for message in messages:
        if not isinstance(message, dict):
            batch.count({"message that isn't an object": 1}, ())
            continue
        batch.count(message, MESSAGE)
        native = str(message.get("uuid") or "")
        at = _when(message.get("created_at"), at + 0.001)
        sender = message.get("sender")
        if sender == "human":
            exchange = native or f"at:{at}"
        elif sender != "assistant":
            batch.count({f"sender {sender}": 1}, ())
            continue
        said = []
        parts = message.get("content")
        for part in parts if isinstance(parts, list) else []:
            kind = part.get("type") if isinstance(part, dict) else None
            if kind not in PARTS:
                batch.count({f"content {kind}": 1}, ())
            elif kind in ("text", "voice_note") and str(part.get("text") or "").strip():
                said.append(str(part["text"]).strip())
            elif kind == "tool_use":
                calls[str(part.get("id") or len(calls))] = (part, at, exchange)
            elif kind == "tool_result":
                finish(held, calls.pop(str(part.get("tool_use_id")), None), part)
        text = "\n\n".join(said) or ("" if parts else str(message.get("text") or "").strip())
        if text:
            held.turns.append(
                Turn(
                    key=f"message:{native or at}",
                    voice="you" if sender == "human" else "assistant",
                    text=text,
                    at=at,
                    exchange=exchange,
                    model=str(message.get("model") or talk.get("model") or "") or None
                    if sender == "assistant"
                    else None,
                    aside=bool(live) and native not in live,
                    native_id=native,
                )
            )
    for held_call in calls.values():
        finish(held, held_call, {})


def finish(
    held: Conversation, call: tuple[dict[str, Any], float, str] | None, result: dict[str, Any]
) -> None:
    if call is None:
        return
    part, at, exchange = call
    held.calls.append(
        ToolCall(
            key=str(part.get("id") or f"{at}:{part.get('name')}"),
            name=str(part.get("name") or "tool"),
            target=touched(part.get("input")),
            at=at,
            exchange=exchange,
            ok=None if not result else not result.get("is_error"),
            output=output_text(result.get("content")),
        )
    )
