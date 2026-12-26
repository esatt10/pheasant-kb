from __future__ import annotations

import json
import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from pheasant_capture.ai_history import collector

DAYS = 30
HELD_OVER = 0.01
CLAUDE = {
    "user",
    "assistant",
    "system",
    "summary",
    "attachment",
    "progress",
    "file-history-snapshot",
    "queue-operation",
    "last-prompt",
    "custom-title",
    "ai-title",
    "agent-name",
    "permission-mode",
    "mode",
    "pr-link",
    "tag",
}
CODEX = {"session_meta", "turn_context", "response_item", "event_msg", "compacted"}
ANTIGRAVITY = {
    "USER_INPUT",
    "PLANNER_RESPONSE",
    "CONVERSATION_HISTORY",
    "EPHEMERAL_MESSAGE",
    "CHECKPOINT",
}
NOT_TYPED = (
    "<command-",
    "<local-command",
    "<system-reminder",
    "<environment_context",
    "<user_instructions",
    "<task-notification",
    "# AGENTS.md",
    "Caveat:",
    "[Request interrupted",
)


class File:
    def __init__(self, product: str, output: bool) -> None:
        self.product = product
        self.output = output
        self.session = ""
        self.cwd = ""
        self.model = ""
        self.events: list[dict[str, Any]] = []
        self.said: tuple[str, float] | None = None
        self.exchange = ""
        self.records = 0
        self.unknown: dict[str, int] = {}

    def odd(self, name: str) -> None:
        self.unknown[name] = self.unknown.get(name, 0) + 1

    def add(self, kind: str, at: float, **more: Any) -> None:
        hook = {
            "hook_event_name": kind,
            "session_id": self.session,
            "prompt_id": self.exchange,
            "cwd": self.cwd,
            "model": self.model,
            **more,
        }
        self.events.append(
            {
                "history": True,
                "product": self.product,
                "route": "disk",
                "at": at,
                "hook": collector.slim(hook, self.output),
            }
        )

    def close(self) -> None:
        if self.said and self.exchange:
            self.add("Stop", self.said[1], last_assistant_message=self.said[0])
        self.said = None

    def ask(self, text: str, key: str, at: float) -> None:
        self.close()
        self.exchange = key
        self.add("UserPromptSubmit", at, prompt=text)


def when(value: Any) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def records(path: Path) -> Iterator[dict[str, Any] | None]:
    with path.open(encoding="utf-8", errors="replace") as held:
        for line in held:
            if line.strip():
                try:
                    entry = json.loads(line)
                except ValueError:
                    entry = None
                yield entry if isinstance(entry, dict) else None


def words(content: Any, kinds: tuple[str, ...]) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts = [
        str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") in kinds
    ]
    return "\n\n".join(p for p in parts if p.strip()).strip()


def claude(path: Path, output: bool) -> File:
    out = File("claude-code", output)
    calls: dict[str, dict[str, Any]] = {}
    for entry in records(path):
        out.records += 1
        kind = (entry or {}).get("type")
        if entry is None or kind not in CLAUDE:
            out.odd(str(kind or "unreadable line"))
            continue
        if kind not in ("user", "assistant") or entry.get("isMeta") or entry.get("isSidechain"):
            continue
        out.session = str(entry.get("sessionId") or out.session or path.stem)
        out.cwd = str(entry.get("cwd") or out.cwd)
        at = when(entry.get("timestamp"))
        message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
        content = message.get("content")
        if kind == "assistant":
            out.model = str(message.get("model") or out.model)
            text = words(content, ("text",))
            if text:
                out.said = (text, at)
            for part in content if isinstance(content, list) else []:
                if isinstance(part, dict) and part.get("type") == "tool_use":
                    calls[str(part.get("id"))] = part
            continue
        for part in content if isinstance(content, list) else []:
            if isinstance(part, dict) and part.get("type") == "tool_result":
                call = calls.pop(str(part.get("tool_use_id")), None)
                if call:
                    failed = bool(part.get("is_error"))
                    result = part.get("content")
                    out.add(
                        "PostToolUse",
                        at,
                        tool_name=call.get("name"),
                        tool_use_id=call.get("id"),
                        tool_input=call.get("input"),
                        tool_response={"error": result or True} if failed else result or "",
                    )
        text = words(content, ("text",))
        if text and not entry.get("isCompactSummary") and not text.startswith(NOT_TYPED):
            out.ask(text, str(entry.get("promptId") or entry.get("uuid") or at), at)
    out.close()
    return out


def codex(path: Path, output: bool) -> File:
    out = File("codex", output)
    calls: dict[str, dict[str, Any]] = {}
    turn = ""
    for entry in records(path):
        out.records += 1
        kind = (entry or {}).get("type")
        payload = (entry or {}).get("payload")
        if entry is None or kind not in CODEX or not isinstance(payload, dict):
            out.odd(str(kind or "unreadable line"))
            continue
        at = when(entry.get("timestamp"))
        if kind == "session_meta":
            out.session = str(payload.get("id") or out.session)
            out.cwd = str(payload.get("cwd") or out.cwd)
        elif kind == "turn_context":
            out.model = str(payload.get("model") or out.model)
            out.cwd = str(payload.get("cwd") or out.cwd)
            turn = str(payload.get("turn_id") or "")
        elif kind == "response_item":
            item = payload.get("type")
            text = words(payload.get("content"), ("input_text", "output_text", "text"))
            if item == "message" and payload.get("role") == "user" and text:
                if not text.startswith(NOT_TYPED):
                    out.ask(text, turn or f"disk:{at}", at)
            elif item == "message" and payload.get("role") == "assistant" and text:
                out.said = (text, at)
            elif item in ("function_call", "custom_tool_call"):
                calls[str(payload.get("call_id"))] = payload
            elif item in ("function_call_output", "custom_tool_call_output"):
                call = calls.pop(str(payload.get("call_id")), None)
                if call:
                    out.add(
                        "PostToolUse",
                        at,
                        tool_name=call.get("name"),
                        tool_use_id=call.get("call_id"),
                        tool_input=call.get("arguments") or call.get("input"),
                        tool_response=payload.get("output"),
                    )
    out.session = out.session or path.stem
    out.close()
    return out


def antigravity(path: Path, output: bool) -> File:
    out = File("antigravity", output)
    out.session = path.parents[2].name
    steps: dict[Any, dict[str, Any]] = {}
    for entry in records(path):
        out.records += 1
        if entry is None or "type" not in entry or "step_index" not in entry:
            out.odd(str((entry or {}).get("type") or "unreadable line"))
            continue
        steps[entry["step_index"]] = entry
    asked: dict[str, Any] = {}
    for index in sorted(steps, key=lambda i: (isinstance(i, str), i)):
        entry = steps[index]
        at = when(entry.get("created_at"))
        text = entry.get("content") if isinstance(entry.get("content"), str) else ""
        if entry["type"] == "USER_INPUT" and text:
            if "<USER_REQUEST>" in text:
                text = text.split("<USER_REQUEST>", 1)[1].split("</USER_REQUEST>", 1)[0]
            asked = {"prompt": text.strip(), "step": index}
            out.add("PreInvocation", at)
        elif entry["type"] == "PLANNER_RESPONSE" and text and not entry.get("tool_calls"):
            out.add("Stop", at)
            asked = {**asked, "answer": text, "said_at": entry.get("created_at")}
            asked["model"] = entry.get("model")
        else:
            continue
        hook = out.events[-1]["hook"]
        hook.update({"conversationId": out.session, "turn": dict(asked)})
    return out


FILES = {
    "claude-code": (claude, "*/*.jsonl"),
    "codex": (codex, "*/*/*/rollout-*.jsonl"),
    "antigravity": (antigravity, "*/.system_generated/logs/transcript.jsonl"),
}


def scan(product: str, *, output: bool = False, now: float | None = None) -> dict[str, Any]:
    reader, pattern = FILES[product]
    oldest = (now or time.time()) - DAYS * collector.DAY
    events: list[dict[str, Any]] = []
    unknown: dict[str, int] = {}
    seen = files = skipped = 0
    for folder in collector.homes()[product]:
        for path in sorted(Path(folder).glob(pattern)):
            if path.stat().st_mtime < oldest:
                continue
            read = reader(path, output)
            files += 1
            seen += read.records
            for name, count in read.unknown.items():
                unknown[name] = unknown.get(name, 0) + count
            repo = collector.repository(read.cwd)
            if repo.pop("log", "") in ("off", "false"):
                skipped += 1
                continue
            repo.pop("top", None)
            events += [{**e, "repo": repo} for e in read.events if e["at"] >= oldest]
    share = sum(unknown.values()) / seen if seen else 0.0
    return {
        "product": product,
        "files": files,
        "left_out": skipped,
        "records": seen,
        "unknown": unknown,
        "held": share > HELD_OVER,
        "events": [] if share > HELD_OVER else events,
    }
