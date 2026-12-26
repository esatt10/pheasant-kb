from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from pheasant.security.content_guard import Policy, Scanner

ALWAYS_HELD = ("secrets", "identifiers", "custom")
PUBLIC_HELD = ("contact", "personal")
MAX_QUERY_CHARS = 400
_WORD = re.compile(r"[^\W_][\w'.+#-]*", re.UNICODE)
COMMON = frozenset(
    """a an and are as at be by can do does for from has have how i in is it its
    latest new news of on or recent the this to vs was what when where which who
    why will with best guide official documentation docs release version compare
    comparison overview example examples price pricing""".split()
)


@dataclass
class EgressDecision:
    allowed: bool
    destination: str
    query: str
    reason: str | None = None
    held: dict[str, int] = field(default_factory=dict)

    @property
    def held_total(self) -> int:
        return sum(self.held.values())

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"allowed": self.allowed, "destination": self.destination}
        if self.reason:
            out["reason"] = self.reason
        if self.held:
            out["held"] = dict(self.held)
        return out


def words(text: str | None) -> set[str]:
    return {w.lower().strip(".'") for w in _WORD.findall(text or "") if w}


def terms_from(texts: Iterable[str | None]) -> set[str]:
    found: set[str] = set()
    for text in texts:
        found |= words(text)
    return found


def check(
    query: str | None,
    *,
    destination: str,
    public: bool = True,
    outbound: bool = True,
    allowed_terms: set[str] | None = None,
    policy: Policy | None = None,
    limit: int = MAX_QUERY_CHARS,
) -> EgressDecision:
    text = " ".join((query or "").split())[:limit]
    if not outbound:
        return EgressDecision(False, destination, "", "private")
    if not text:
        return EgressDecision(False, destination, "", "empty")
    held: dict[str, int] = {}
    scanner = Scanner(policy or Policy(), salt="egress")
    cut = ALWAYS_HELD + (PUBLIC_HELD if public else ())
    spans: list[tuple[int, int]] = []
    for detector, start, end, _value in scanner._matches(text):
        if detector.category not in cut:
            continue
        if any(start < e and s < end for s, e in spans):
            continue
        spans.append((start, end))
        held[detector.category] = held.get(detector.category, 0) + 1
    if spans:
        spans.sort()
        pieces: list[str] = []
        cursor = 0
        for start, end in spans:
            pieces.append(text[cursor:start])
            cursor = end
        pieces.append(text[cursor:])
        text = " ".join("".join(pieces).split())
    if public and allowed_terms is not None:
        kept: list[str] = []
        for token in text.split():
            bare = token.lower().strip(".,;:!?()[]{}\"'")
            if not bare or bare in COMMON or bare in allowed_terms or not _WORD.search(bare):
                kept.append(token)
                continue
            if bare.isdigit() and len(bare) <= 4:
                kept.append(token)
                continue
            held["unrelated"] = held.get("unrelated", 0) + 1
        text = " ".join(kept)
    if not (words(text) - COMMON):
        return EgressDecision(False, destination, "", "nothing_left", held)
    return EgressDecision(True, destination, text, None, held)
