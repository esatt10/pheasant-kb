from __future__ import annotations

from typing import Any

from pheasant_capture.ai_history.model import Batch, Conversation, Group, ToolCall, Turn
from pheasant_capture.ai_history.readers.exports.files import Export
from pheasant_capture.trail import _when

PRODUCT = "chatgpt"
READER = "chatgpt-export/1"
FILES = r"(^|/)conversations(-\d+)?\.json$"
TALK = {
    "title",
    "create_time",
    "update_time",
    "mapping",
    "moderation_results",
    "current_node",
    "plugin_ids",
    "conversation_id",
    "conversation_template_id",
    "gizmo_id",
    "gizmo_type",
    "is_archived",
    "is_starred",
    "safe_urls",
    "blocked_urls",
    "default_model_slug",
    "conversation_origin",
    "voice",
    "async_status",
    "disabled_tool_ids",
    "is_do_not_remember",
    "is_read_only",
    "is_study_mode",
    "memory_scope",
    "context_scopes",
    "sugar_item_id",
    "sugar_item_visible",
    "pinned_time",
    "owner",
    "id",
    "project_id",
    "project_name",
    "gizmo_name",
    "is_temporary_chat",
}
NODE = {"id", "message", "parent", "children"}
MESSAGE = {
    "id",
    "author",
    "create_time",
    "update_time",
    "content",
    "status",
    "end_turn",
    "weight",
    "metadata",
    "recipient",
    "channel",
}
HIDDEN = {
    "thoughts",
    "reasoning_recap",
    "model_editable_context",
    "user_editable_context",
    "system_error",
}
SPOKEN = {"text", "multimodal_text"}
KINDS = SPOKEN | HIDDEN | {"code", "execution_output", "tether_quote", "tether_browsing_display"}
KINDS |= {
    "sonic_webpage",
    "computer_output",
    "app_pairing_content",
    "super_widget",
    "citable_code_output",
}


def finds(export: Export) -> bool:
    for member in export.named(FILES)[:1]:
        held = export.json(member)
        return isinstance(held, list) and (not held or "mapping" in held[0])
    return False


def group_of(talk: dict[str, Any]) -> Group:
    native = str(talk.get("project_id") or talk.get("conversation_template_id") or "")
    native = native or str(talk.get("gizmo_id") or "")
    if not native:
        return Group()
    project = native.startswith("g-p-") or talk.get("gizmo_type") == "snorlax"
    project = project or bool(talk.get("project_id"))
    word = "Project" if project else "GPT"
    name = str(talk.get("project_name") or talk.get("gizmo_name") or f"{word} {native[-6:]}")
    return Group("project" if project else "gpt", native, name)


def path_to(mapping: dict[str, Any], end: Any) -> list[str]:
    out: list[str] = []
    seen = set()
    while end in mapping and end not in seen:
        seen.add(end)
        out.append(str(end))
        end = (mapping[end] or {}).get("parent")
    return out[::-1]


def text_of(content: dict[str, Any]) -> str:
    if content.get("content_type") not in SPOKEN:
        return ""
    parts = content.get("parts")
    parts = parts if isinstance(parts, list) else [content.get("text")]
    said = []
    for part in parts:
        if isinstance(part, str) and part.strip():
            said.append(part.strip())
        elif isinstance(part, dict) and part.get("content_type") == "audio_transcription":
            said.append(str(part.get("text") or "").strip())
    return "\n\n".join(s for s in said if s)


def read(batch: Batch, export: Export) -> None:
    for talk in export.lists(export.named(FILES)):
        if not isinstance(talk, dict):
            batch.count({"conversation that isn't an object": 1}, ())
            continue
        batch.count(talk, TALK)
        native = str(talk.get("conversation_id") or talk.get("id") or "")
        mapping = talk.get("mapping")
        if not native or not isinstance(mapping, dict):
            batch.count({"conversation without a tree": 1}, ())
            continue
        if talk.get("is_temporary_chat"):
            continue
        held = batch.conversation(native)
        held.group = group_of(talk)
        held.title = str(talk.get("title") or "").strip()
        held.title_from_product = bool(held.title)
        live = path_to(mapping, talk.get("current_node"))
        branches(batch, held, talk, mapping, set(live))


def branches(
    batch: Batch, held: Conversation, talk: dict[str, Any], mapping: dict[str, Any], live: set[str]
) -> None:
    started = _when(talk.get("create_time"), 0.0)
    exchange: dict[str, str] = {}
    at_of: dict[str, float] = {}
    for node_id in ordered(mapping):
        node = mapping[node_id] or {}
        batch.count(node, NODE)
        parent = str(node.get("parent") or "")
        exchange[node_id] = exchange.get(parent, f"start:{held.native_id}")
        at_of[node_id] = at_of.get(parent, started)
        message = node.get("message")
        if not isinstance(message, dict):
            continue
        batch.count(message, MESSAGE)
        at = _when(message.get("create_time"), at_of[node_id] + 0.001)
        at_of[node_id] = at
        content = message.get("content") if isinstance(message.get("content"), dict) else {}
        kind = str(content.get("content_type") or "text")
        if kind not in KINDS:
            batch.count({f"content {kind}": 1}, ())
        author = message.get("author") if isinstance(message.get("author"), dict) else {}
        role = str(author.get("role") or "")
        meta = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
        if role == "user" and not meta.get("is_user_system_message"):
            exchange[node_id] = node_id
        if meta.get("is_visually_hidden_from_conversation") or kind in HIDDEN:
            continue
        aside = bool(live) and node_id not in live
        if role == "tool":
            held.calls.append(
                ToolCall(
                    key=node_id,
                    name=str(author.get("name") or "tool"),
                    target="",
                    at=at,
                    exchange=exchange[node_id],
                    ok=message.get("status") != "finished_with_error",
                    output=text_of(content) or str(content.get("text") or "") or None,
                )
            )
            continue
        if role == "assistant" and message.get("recipient") not in (None, "all"):
            continue
        text = text_of(content)
        voice = {"user": "you", "assistant": "assistant", "system": "product"}.get(role)
        if not text or not voice:
            continue
        held.turns.append(
            Turn(
                key=f"message:{node_id}",
                voice=voice,
                text=text,
                at=at,
                exchange=exchange[node_id],
                model=str(meta.get("model_slug") or "") or None if voice == "assistant" else None,
                aside=aside,
                native_id=node_id,
            )
        )


def ordered(mapping: dict[str, Any]) -> list[str]:
    roots = [k for k, v in mapping.items() if (v or {}).get("parent") not in mapping]
    out: list[str] = []
    seen: set[str] = set()
    waiting = [str(r) for r in reversed(roots)]
    while waiting:
        node = waiting.pop()
        if node in seen or node not in mapping:
            continue
        seen.add(node)
        out.append(node)
        waiting += [str(c) for c in reversed((mapping[node] or {}).get("children") or [])]
    return out
