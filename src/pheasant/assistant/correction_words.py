from __future__ import annotations

import re
from dataclasses import dataclass

_EXPLICIT = re.compile(
    r"^(?:@correct\b[:,]?|correction\s*[:,-]|(?:please )?correct (?:that|this|it) to\b)\s*(.*)$",
    re.I | re.S,
)
_WRONG = re.compile(
    r"^(?:no[,.!;:-]+\s*)?(?:(?:sorry|hm+)[, ]+)?"
    r"(?:that(?:'s| is| was)|this is|it(?:'s| is)|the answer is|you(?:'re| are)|your answer is)"
    r"(?: just| simply| actually)? (?:wrong|incorrect|not (?:right|correct|true)|false|mistaken"
    r"|out of date|outdated)\b[\s,.:;!-]*(.*)$",
    re.I | re.S,
)
_RIGHT = re.compile(
    r"^(?:the (?:correct|right|actual|real) (?:answer|value|number|name) (?:is|was)"
    r"|(?:it|that) should (?:be|say|read))\s*:?\s*(.*)$",
    re.I | re.S,
)
_SOFT = re.compile(r"^(?:no|nope|actually|wrong)\s*[,.!:;-]+\s*(.*)$", re.I | re.S)
_FIELD = re.compile(
    r"^(?:please )?(?:change|set|update|correct|fix) (?:the )?.+? (?:of|for|at) .+? to .+$",
    re.I | re.S,
)
_POLITE = re.compile(
    r"^(?:thanks|thank you|problem|worries|need|never mind|that'?s (?:all|it|fine))", re.I
)


@dataclass(frozen=True)
class Heard:
    correct: str
    needs_field: bool = False
    sure: bool = True


def read(text: str, answered: bool) -> Heard | None:
    said = " ".join(str(text or "").replace("’", "'").split())
    if not said or len(said) > 4_000:
        return None
    if found := _EXPLICIT.match(said):
        return Heard(found[1].strip())
    if said.endswith("?"):
        return None
    if answered:
        for pattern in (_WRONG, _RIGHT):
            if found := pattern.match(said):
                rest = found[1].strip()
                return Heard("" if _POLITE.match(rest) else rest)
        found = _SOFT.match(said)
        if found and found[1].strip() and not _POLITE.match(found[1].strip()):
            return Heard(found[1].strip(), sure=False)
    if _FIELD.match(said):
        return Heard(said, needs_field=True, sure=False)
    return None
