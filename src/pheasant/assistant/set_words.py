from __future__ import annotations

import re
from collections.abc import Iterable

_SAVE = re.compile(
    r"^(?:please )?(?:save|keep|remember) (?:that|this|it|these|those|(?:these|those|the) steps)"
    r" as (?:(?:a|the|my) set (?:called |named )?)?(?P<name>\S.{0,99}?)[.!]?$",
    re.I | re.S,
)
_OTHER = re.compile(
    r"^(?:an? |the |my )?(?:report|page|document|doc|file|finding|draft|brief|note|record|private"
    r"|pdf|image|source)\b",
    re.I,
)
_SHOW = re.compile(
    r"^(?:show (?:me )?|list |what are )?(?:my |the |all (?:my )?)?(?:action )?sets"
    r"(?: i have)?[.?!]?$",
    re.I,
)
_LEAD = r"(?:please )?(?:(?P<verb>run|start|do|use) )?(?:the |my )?(?:set )?"
_END = (
    r"(?: set)?(?: (?:again|now|please))*(?: (?:for|on|with) (?P<given>.+?))?(?: (?:now|please))?"
)


def saved_as(text: str) -> str | None:
    found = _SAVE.match(" ".join(text.split()))
    if found is None or _OTHER.match(found["name"]):
        return None
    return found["name"].strip(" \"'“”")


def shows(text: str) -> bool:
    return bool(_SHOW.match(" ".join(text.split())))


def runs(text: str, names: Iterable[str]) -> tuple[str, str] | None:
    said = " ".join(text.split()).strip(" .!")
    for name in sorted(set(names), key=len, reverse=True):
        found = re.fullmatch(rf"{_LEAD}[\"“]?{re.escape(name)}[\"”]?{_END}", said, re.I)
        if found:
            return name, (found["given"] or "").strip()
    return None


def several(given: str) -> list[str]:
    parts = re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", given)
    return [one.strip(" \"'“”") for one in parts if one.strip()]
