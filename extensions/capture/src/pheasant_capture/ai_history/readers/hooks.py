from __future__ import annotations

import json
from typing import Any

from pheasant_capture.ai_history.model import (
    OPEN,
    Batch,
    Conversation,
    Group,
    ToolCall,
    Turn,
    digest,
)

TARGETS = (
    "file_path",
    "path",
    "Path",
    "notebook_path",
    "url",
    "query",
    "pattern",
    "command",
    "CommandLine",
    "description",
)
FAILED = ("error", "Error", "is_error", "isError")


def group_of(event: dict[str, Any], cwd: str, kind: str = "repository") -> Group:
    repo = event.get("repo")
    repo = repo if isinstance(repo, dict) else {}
    root = str(repo.get("root") or cwd or "").replace("\\", "/").rstrip("/")
    remote = str(repo.get("remote") or "").strip()
    name = str(repo.get("name") or "").strip() or root.rsplit("/", 1)[-1]
    if not name:
        return Group()
    native = f"remote:{remote.lower()}" if remote else f"root:{root.lower()}"
    text = repo.get("instructions")
    return Group(
        kind=kind,
        native_id=native,
        name=name[:200],
        instructions=str(text) if text else None,
        instructions_name=str(repo.get("instructions_name") or "") or None,
    )


def touched(tool_input: Any) -> str:
    if isinstance(tool_input, str):
        try:
            tool_input = json.loads(tool_input)
        except ValueError:
            return tool_input[:300]
    if not isinstance(tool_input, dict):
        return ""
    for name in TARGETS:
        value = tool_input.get(name)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())[:300]
    return ""


def worked(response: Any) -> bool | None:
    if response is None:
        return None
    if isinstance(response, dict):
        if response.get("ok") is not None:
            return bool(response["ok"])
        return not any(response.get(name) for name in FAILED)
    if isinstance(response, str):
        return not response.lstrip().lower().startswith("error")
    return True


def output_text(response: Any) -> str | None:
    if response in (None, "", {}, []):
        return None
    return response if isinstance(response, str) else json.dumps(response, ensure_ascii=False)


def prompt(talk: Conversation, hook: dict[str, Any], at: float, exchange: str) -> None:
    text = str(hook.get("prompt") or "").strip()
    if text:
        talk.turns.append(
            Turn(
                key=f"prompt:{exchange}",
                voice="you",
                text=text,
                at=at,
                exchange=exchange,
                native_id=exchange,
            )
        )


def reply(
    talk: Conversation,
    hook: dict[str, Any],
    at: float,
    exchange: str,
    text: Any = None,
    speaker: str | None = None,
) -> None:
    said = str(text if text is not None else hook.get("last_assistant_message") or "").strip()
    if said:
        talk.turns.append(
            Turn(
                key=f"reply:{exchange if exchange != OPEN else int(at)}:{digest(said)[:16]}",
                voice="assistant",
                text=said,
                at=at,
                exchange=exchange,
                model=str(hook.get("model") or "") or None,
                speaker=speaker,
                native_id=exchange,
            )
        )


def tool(talk: Conversation, hook: dict[str, Any], at: float, exchange: str) -> None:
    name = str(hook.get("tool_name") or "").strip()
    if not name:
        return
    response = hook.get("tool_response")
    target = touched(hook.get("tool_input"))
    key = str(hook.get("tool_use_id") or digest(name, target, at)[:24])
    failed = hook.get("hook_event_name") == "PostToolUseFailure" or hook.get("error")
    talk.calls.append(
        ToolCall(
            key=key,
            name=name[:200],
            target=target,
            at=at,
            exchange=exchange,
            ok=False if failed else worked(response),
            output=output_text(response),
        )
    )


def exchange_of(hook: dict[str, Any], session: str, at: float) -> str:
    given = hook.get("prompt_id") or hook.get("turn_id")
    if given:
        return str(given)
    text = hook.get("prompt")
    return f"at:{digest(session, text, int(at))[:20]}" if text else OPEN


def read(batch: Batch, event: dict[str, Any], hook: dict[str, Any], at: float) -> None:
    session = str(hook.get("session_id") or "").strip()
    if not session:
        batch.unknown["session_id missing"] = batch.unknown.get("session_id missing", 0) + 1
        return
    name = str(hook.get("hook_event_name") or "")
    child = str(hook.get("agent_id") or "")
    speaker = str(hook.get("agent_type") or "") or None
    if child and name in ("SubagentStop", "SubagentStart") and not speaker:
        return
    talk = batch.conversation(f"{session}/{child}" if child else session)
    talk.group = group_of(event, str(hook.get("cwd") or ""))
    if child:
        talk.parent = session
    exchange = exchange_of(hook, session, at)
    if name == "UserPromptSubmit":
        prompt(talk, hook, at, exchange)
    elif name in ("Stop", "SubagentStop"):
        reply(talk, hook, at, exchange, speaker=speaker if child else None)
    elif name in ("PostToolUse", "PostToolUseFailure"):
        tool(talk, hook, at, exchange)
    elif name == "SessionStart" and hook.get("source") != "compact":
        talk.sittings.append(at)
    elif name == "ConversationGone":
        talk.gone = str(hook.get("reason") or "deleted")
