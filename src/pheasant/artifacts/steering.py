from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from pheasant.artifacts.policy import STEERING_KINDS, MemoryPolicy, admits
from pheasant.registry.kb_names import owner_of

__all__ = [
    "STEERING_KINDS",
    "Steering",
    "for_caller",
    "for_sources",
    "load_steering",
    "load_steering_records",
    "parse_rule",
]

MAX_ALIAS_TERMS = 8
MAX_RULES = 64

_TRIGGER_SPLIT = re.compile(r"[^A-Za-z0-9]+")

_ARROW = re.compile(r"\s*(?:->|→|=>)\s*")
_WHEN = re.compile(
    r"\bwhen\s*:\s*(?P<when>[^\n]*?)\s*(?:->|→|=>)\s*prefer\s*:\s*(?P<prefer>[^\n]+)",
    re.I,
)
_NEVER = re.compile(r"\bnever\s*:\s*(?P<never>[^\n]+)", re.I)


def _trigger_fires(trigger: str, present: set[str]) -> bool:
    if trigger in present:
        return True
    parts = {part for part in _TRIGGER_SPLIT.split(trigger) if len(part) > 1}
    return bool(parts) and parts <= present


def _terms(value: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for part in re.split(r"[,;]", value or ""):
        term = part.strip().strip("`\"'").lower()
        if term and term not in seen:
            seen.add(term)
            out.append(term)
    return out


@dataclass(frozen=True)
class Steering:
    aliases: dict[str, list[str]] = field(default_factory=dict)
    preferences: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = ()
    exclusions: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.aliases or self.preferences or self.exclusions)

    def expand(self, tokens: list[str]) -> list[str]:
        if not self.aliases:
            return tokens
        extra: set[str] = set()
        present = set(tokens)
        for trigger, values in self.aliases.items():
            if not _trigger_fires(trigger, present):
                continue
            for value in values:
                for word in re.split(r"[\s_\-]+", value):
                    word = word.strip().lower()
                    if word and len(word) > 1 and word not in present:
                        extra.add(word)
        return sorted(present | extra)

    def prefers(self, query_tokens: list[str]) -> tuple[str, ...]:
        wanted = set(query_tokens)
        out: list[str] = []
        for triggers, paths in self.preferences:
            for trigger in triggers:
                if _trigger_fires(trigger, wanted):
                    out.extend(paths)
                    break
        return tuple(dict.fromkeys(out))

    def describe(self) -> dict[str, Any]:
        return {
            "aliases": {key: list(value) for key, value in sorted(self.aliases.items())},
            "preferences": [
                {"when": list(triggers), "prefer": list(paths)}
                for triggers, paths in self.preferences
            ],
            "exclusions": list(self.exclusions),
        }


def parse_rule(kind: str, text: str) -> tuple[str, Any] | None:
    text = (text or "").strip()
    if not text:
        return None

    if kind == "alias":
        left, _, right = text.partition("\n")[0].partition("->")
        if not right:
            parts = _ARROW.split(text.splitlines()[0], maxsplit=1)
            if len(parts) != 2:
                return None
            left, right = parts
        term = left.strip().strip("`\"'").lower()
        values = _terms(right)[:MAX_ALIAS_TERMS]
        if not term or not values:
            return None
        return ("alias", (term, values))

    if kind == "preference":
        match = _WHEN.search(text)
        if not match:
            return None
        triggers = tuple(_terms(match.group("when")))
        paths = tuple(_terms(match.group("prefer")))
        if not triggers or not paths:
            return None
        return ("preference", (triggers, paths))

    if kind == "exclusion":
        match = _NEVER.search(text)
        if not match:
            return None
        paths = tuple(_terms(match.group("never")))
        return ("exclusion", paths) if paths else None

    return None


def load_steering_records(state: Any) -> list[dict[str, Any]]:
    try:
        rows = state.rows(
            "SELECT m.record_id, m.source_id, m.scope, m.subject, m.kind, m.written_by, "
            "m.valid_from, m.valid_until, c.chunk_index, c.text "
            "FROM memory_records m JOIN chunks c ON c.artifact_id = m.artifact_id "
            "WHERE m.kind <> 'fact' ORDER BY m.record_id, c.chunk_index"
        )
    except Exception:  # pragma: no cover - state store older than 33.5
        return []
    records: dict[str, dict[str, Any]] = {}
    pieces: dict[str, list[str]] = {}
    for row in rows:
        record = dict(row)
        record_id = str(record.get("record_id") or "")
        text = str(record.pop("text", "") or "")
        record.pop("chunk_index", None)
        records.setdefault(record_id, record)
        pieces.setdefault(record_id, []).append(text)
    for record_id, record in records.items():
        record["text"] = " ".join(pieces[record_id])
    return list(records.values())


def for_caller(records: list[dict[str, Any]], principal: str | None) -> list[dict[str, Any]]:
    return [
        record
        for record in records
        if record.get("scope") == "org" or (record.get("written_by") or None) == (principal or None)
    ]


def for_sources(records: list[dict[str, Any]], names: Iterable[str]) -> list[dict[str, Any]]:
    searched = {owner_of(name, "") for name in names} or {""}
    if len(searched) > 1:
        return []
    return [r for r in records if owner_of(str(r.get("source_id") or ""), "") in searched]


def load_steering(
    records: list[dict[str, Any]],
    policy: MemoryPolicy,
    *,
    now: str,
    enabled: bool = False,
    kinds: tuple[str, ...] | None = None,
) -> Steering:
    if not enabled or not records:
        return Steering()
    allowed = STEERING_KINDS if kinds is None else tuple(kinds)
    if not allowed:
        return Steering()
    rule_policy = replace(policy, mode="auto", include_rules=True)

    aliases: dict[str, list[str]] = {}
    preferences: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
    exclusions: list[str] = []

    for record in sorted(records, key=lambda r: str(r.get("record_id") or ""))[:MAX_RULES]:
        kind = str(record.get("kind") or "")
        if kind not in STEERING_KINDS or kind not in allowed:
            continue
        if not admits(rule_policy, record, now=now):
            continue
        parsed = parse_rule(kind, str(record.get("text") or ""))
        if parsed is None:
            continue
        name, value = parsed
        if name == "alias":
            term, values = value
            aliases.setdefault(term, [])
            for item in values:
                if item not in aliases[term]:
                    aliases[term].append(item)
        elif name == "preference":
            preferences.append(value)
        else:
            exclusions.extend(value)

    return Steering(
        aliases=aliases,
        preferences=tuple(preferences),
        exclusions=tuple(dict.fromkeys(exclusions)),
    )
