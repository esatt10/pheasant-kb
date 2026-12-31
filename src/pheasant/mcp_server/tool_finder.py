from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence
from difflib import get_close_matches
from typing import Any

HIDDEN = frozenset({"principal", "principal_groups"})
BEST, MOST, ALSO = 6, 20, 16
MOST_NAMED = 5
LONGEST_SAYS = 220

WORTH = (4.0, 3.0, 2.0, 1.0)

_WORDS = re.compile(r"[a-z0-9]+")
_ENDINGS = ("ies", "ing", "ed", "es", "s")
_SAME = (
    ("delete", "remove", "revoke", "archive"),
    ("make", "create", "new", "start"),
    ("change", "edit", "update", "set", "configure"),
    ("cost", "spend", "price", "usage"),
    ("people", "person", "access", "grant", "member", "permission"),
    ("upload", "submit", "file"),
    ("page", "url", "web", "website", "site"),
    ("refresh", "reread", "sync", "reindex"),
    ("stop", "cancel", "pause"),
    ("wrong", "correct", "fix"),
    ("broken", "unreadable", "quality", "problem", "fail"),
    ("diagram", "visual", "draw", "chart"),
    ("history", "log", "past", "audit"),
    ("schedule", "recurring", "daily", "weekly"),
    ("collection", "base", "kb"),
)
ALSO_SAID = {
    "archive_documents": "remove delete hide take out a document file folder",
    "browse_source": "folders files tree taxonomy",
    "correct_answer": "wrong answer fix a fact",
    "create_schedule": "run every day morning week hour recurring task cron",
    "describe_retrieval": "what search defaults settings are in force",
    "get_usage": "how much spent cost tokens money bill models",
    "list_access": "who can open see use users people roles",
    "list_document_versions": "how a document changed earlier older history",
    "list_quality_issues": "unreadable broken failed files problems",
    "manage_knowledge_base": "delete remove archive restore rename share who can open members",
    "recheck_documents": "refresh check web pages website again",
    "scan_for_sensitive_content": "find secrets passwords keys personal data",
    "set_region_controls": "spend limit budget kill switch suspend",
    "remove_source": "take out a source completely delete",
    "start_evaluation": "measure search retrieval quality score",
    "submit_documents": "upload add files text",
    "unwatch": "stop watching a question",
}

_COMMON = frozenset(
    "a an and are as at be by can do does for from get give how i in into is it its let list me my "
    "of on one or our show so tell that the their them there this to use we what when where which "
    "who with you your".split()
)


def stem(word: str) -> str:
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            root = word[: -len(ending)]
            return f"{root}y" if ending == "ies" else root.rstrip("e")
    return word.rstrip("e") if len(word) > 3 else word


_ALIKE: dict[str, frozenset[str]] = {}
for _group in _SAME:
    for _word in _group:
        _ALIKE[stem(_word)] = _ALIKE.get(stem(_word), frozenset()) | {stem(w) for w in _group}


def terms(text: str) -> list[str]:
    return [stem(w) for w in _WORDS.findall(text.lower()) if w not in _COMMON]


def says(tool: Any, longest: int = LONGEST_SAYS) -> str:
    first = " ".join((tool.description or "").strip().split("\n\n")[0].split())
    if len(first) <= longest:
        return first
    cut = first[:longest]
    end = max(cut.rfind(". "), cut.rfind("; "))
    return cut[: end + 1] if end > longest // 3 else f"{cut.rsplit(' ', 1)[0]}…"


def _kind(schema: dict[str, Any]) -> str:
    if "enum" in schema:
        return "|".join(str(one) for one in schema["enum"])
    if "const" in schema:
        return str(schema["const"])
    if options := schema.get("anyOf"):
        return "|".join(dict.fromkeys(_kind(one) for one in options if one != {"type": "null"}))
    if schema.get("type") == "array":
        return f"[{_kind(schema.get('items') or {})}]"
    return str(schema.get("type") or "object")


def signature(tool: Any) -> str:
    schema = tool.input_schema or {}
    needed = schema.get("required") or []
    fields = {k: v for k, v in (schema.get("properties") or {}).items() if k not in HIDDEN}
    said = [f"{name}: {_kind(fields[name])}" for name in needed if name in fields]
    for name, field in fields.items():
        if name not in needed:
            default = field.get("default")
            told = f" = {default}" if default not in (None, "", False) else ""
            said.append(f"{name}?: {_kind(field)}{told}")
    return f"{tool.name}({', '.join(said)})"


def reads(tool: Any) -> bool:
    return bool(tool.annotations and tool.annotations.read_only_hint)


def ranked(tools: Sequence[Any], query: str) -> list[Any]:
    wanted = list(dict.fromkeys(terms(query)))
    if not wanted:
        return []
    held = []
    for tool in tools:
        fields = (tool.input_schema or {}).get("properties") or {}
        held.append(
            (
                tool,
                set(terms(tool.name.replace("_", " "))),
                set(terms(ALSO_SAID.get(tool.name, ""))),
                set(terms(says(tool, 10_000))),
                set(terms(f"{tool.description or ''} {' '.join(fields).replace('_', ' ')}"))
                | set(terms(ALSO_SAID.get(tool.name, ""))),
            )
        )
    seen_in: dict[str, int] = {}
    for _, name, _, _, every in held:
        for word in name | every:
            seen_in[word] = seen_in.get(word, 0) + 1

    def rare(word: str) -> float:
        return math.log(1 + len(held) / (1 + seen_in.get(word, 0)))

    def weight(word: str, *places: set[str]) -> float:
        found = (worth for worth, words in zip(WORTH, places, strict=True) if word in words)
        return next(found, 0.0) * rare(word)

    scored = []
    for tool, name, *rest in held:
        score = 0.0
        for word in wanted:
            others = _ALIKE.get(word, frozenset()) - {word}
            score += max(
                weight(word, name, *rest),
                *(0.6 * weight(other, name, *rest) for other in others),
                0.0,
            )
        if score:
            covered = len(name & set(wanted)) / max(len(name), 1)
            scored.append((-(score * (1 + 0.5 * covered)), tool.name, tool))
    return [tool for _, _, tool in sorted(scored, key=lambda one: one[:2])]


def near(name: str, names: Iterable[str]) -> str:
    close = get_close_matches(name, list(names), 3, 0.6)
    return f" Did you mean {', '.join(close)}?" if close else ""


def brief(tool: Any, call_with: str) -> dict[str, str]:
    return {"call": signature(tool), "with": call_with, "says": says(tool)}


def whole(tool: Any, call_with: str) -> dict[str, Any]:
    schema = dict(tool.input_schema or {})
    fields = schema.get("properties") or {}
    schema["properties"] = {k: v for k, v in fields.items() if k not in HIDDEN}
    return {
        "name": tool.name,
        "with": call_with,
        "says": tool.description or "",
        "arguments": schema,
    }
