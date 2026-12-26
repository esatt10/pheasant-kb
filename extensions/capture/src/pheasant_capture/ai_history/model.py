from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

SCHEMA = "pheasant.ai-history/1"
SOURCE_TYPE = "ai_history"
SOURCE_NAME = "conversations"
VOICES = ("you", "assistant", "tool", "other", "product")
VOICE_WORDS = {
    "you": "You said",
    "assistant": "Assistant said",
    "tool": "Tool returned",
    "other": "Someone else",
    "product": "Product added",
}
PRODUCTS = {
    "claude-code": "Claude Code",
    "cowork": "Cowork",
    "codex": "Codex",
    "antigravity": "Antigravity",
    "gemini-cli": "Gemini CLI",
    "claude": "Claude chats",
    "chatgpt": "ChatGPT",
    "gemini": "Gemini",
}
LIVE = ("claude-code", "cowork", "codex", "antigravity", "gemini-cli")
EXPORTED = ("claude", "chatgpt", "gemini")
GROUP_WORDS = {
    "repository": "Repository",
    "project": "Project",
    "gpt": "GPT",
    "gem": "Gem",
    "workspace": "Workspace",
    "none": "No project",
}
SESSION_GAP = 1800.0
OPEN = "open"
SAME_WITHIN = 180.0
HOLD_DAYS = 14
MAX_TEXT = 200_000
PASTED_CHARS = 1500
LINK = re.compile(r"https?://[^\s\"'<>)\]\\]+")


def digest(*parts: Any) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).hexdigest()


def make_id(prefix: str, *parts: Any) -> str:
    return f"{prefix}_{digest(*parts)[:24]}"


def conversation_id(principal: str, product: str, native: str) -> str:
    return make_id("cv", principal, product, native)


def group_id(principal: str, product: str, kind: str, native: str) -> str:
    return make_id("gr", principal, product, kind, native)


def turn_id(conversation: str, key: str) -> str:
    return make_id("tn", conversation, key)


def match_hash(principal: str, voice: str, text: str) -> str:
    return digest(principal, voice, " ".join(text.split()))[:32]


def said_digests(conversation: str, said: str, at: float) -> list[str]:
    bucket = int(at // SAME_WITHIN)
    return [digest(conversation, said, b) for b in (bucket, bucket - 1, bucket + 1)]


def path_of(conversation: str, turn: str) -> str:
    return f"{conversation}/{turn}.md"


def artifact_of(source: str, conversation: str, turn: str) -> str:
    return f"file:{source}:{path_of(conversation, turn)}:branch=none"


def iso(at: float | None) -> str | None:
    if at is None:
        return None
    text = datetime.fromtimestamp(float(at), UTC).isoformat(timespec="milliseconds")
    return text.replace("+00:00", "Z")


def first_words(text: str, limit: int = 70) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else line[:limit].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"


def may_be_pasted(text: str) -> bool:
    return len(text) > PASTED_CHARS or text.count("\n") > 20


@dataclass(frozen=True)
class Group:
    kind: str = "none"
    native_id: str = ""
    name: str = ""
    instructions: str | None = None
    instructions_name: str | None = None
    shared: bool = False


@dataclass(frozen=True)
class Turn:
    key: str
    voice: str
    text: str
    at: float
    exchange: str
    model: str | None = None
    speaker: str | None = None
    aside: bool = False
    native_id: str = ""


@dataclass(frozen=True)
class ToolCall:
    key: str
    name: str
    target: str
    at: float
    exchange: str
    ok: bool | None = None
    output: str | None = None


@dataclass
class Conversation:
    native_id: str
    group: Group = field(default_factory=Group)
    title: str = ""
    title_from_product: bool = False
    parent: str | None = None
    branch_of: str | None = None
    guessed: bool = False
    turns: list[Turn] = field(default_factory=list)
    calls: list[ToolCall] = field(default_factory=list)
    sittings: list[float] = field(default_factory=list)
    gone: str | None = None
    same_as: str | None = None
    known: dict[str, str] = field(default_factory=dict)


@dataclass
class Batch:
    product: str
    route: str
    reader: str
    conversations: dict[str, Conversation] = field(default_factory=dict)
    unknown: dict[str, int] = field(default_factory=dict)
    fields: int = 0

    def conversation(self, native: str) -> Conversation:
        return self.conversations.setdefault(native, Conversation(native))

    def count(self, record: dict[str, Any], known: Iterable[str]) -> None:
        names = set(known)
        self.fields += len(record)
        for name in record:
            if name not in names:
                self.unknown[name] = self.unknown.get(name, 0) + 1
