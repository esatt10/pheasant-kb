from __future__ import annotations

import ast
import json
import re
from typing import Any

_THINK_RE = re.compile(r"<(think|thinking|reasoning)>.*?</\1>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"```[A-Za-z0-9_-]*\s*\n?(.*?)```", re.DOTALL)
_TRAILING_COMMA_RE = re.compile(r",(\s*[}\]])")
_INVALID_ESCAPE_RE = re.compile(r'(?<!\\)\\(?!["\\/bfnrtu])')


def json_object(raw: str | None) -> dict[str, Any] | None:
    found = json_objects(raw)
    return found[0] if found else None


def json_objects(raw: str | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    text = _THINK_RE.sub("", str(raw)).strip()
    found: list[dict[str, Any]] = []
    for block in [text, *_FENCE_RE.findall(text)]:
        found.extend(_objects_in(block))
    return found


def _objects_in(text: str) -> list[dict[str, Any]]:
    text = text.strip()
    found: list[dict[str, Any]] = []
    lenient = _TRAILING_COMMA_RE.sub(r"\1", text)
    for attempt in (text, lenient, _INVALID_ESCAPE_RE.sub(r"\\\\", lenient)):
        if found:
            break
        decoder = json.JSONDecoder()
        index = attempt.find("{")
        while index != -1:
            try:
                value, end = decoder.raw_decode(attempt, index)
            except json.JSONDecodeError:
                index = attempt.find("{", index + 1)
                continue
            if isinstance(value, dict):
                found.append(value)
            elif isinstance(value, list):
                found.extend(item for item in value if isinstance(item, dict))
            index = attempt.find("{", end)
    if not found:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            try:
                value = ast.literal_eval(text[start : end + 1])
            except (ValueError, SyntaxError, MemoryError, RecursionError):
                value = None
            if isinstance(value, dict):
                found.append(value)
    return found
