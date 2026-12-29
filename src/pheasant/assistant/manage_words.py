from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

KBS, KB, USED = "list_knowledge_bases", "describe_knowledge_base", "source_usage"
SPENT = "agent_cost"
CREATE, COPY, RENAME = "create", "copy", "rename"
COMBINE = "combine"
DESCRIBE, SHOW_TO, OWNER = "set_description", "set_visibility", "set_owner"
JOIN, LEAVE, KEEP = "add_member", "remove_member", "keep"
ARCHIVE, RESTORE, REMOVE = "archive", "restore", "remove"
ADD_SOURCES = "add_sources"
ADD_SOURCE, COPY_SOURCE, MOVE_SOURCE = "add_source", "copy_source", "move_source"
REMOVE_SOURCE, SYNC, PAUSE = "remove_source", "sync_source", "pause_source"
RESUME, STOP, SCHEDULE = "resume_source", "stop_sync", "schedule_source"
REMOVE_DOCUMENT, RESTORE_DOCUMENT = "remove_documents", "restore_documents"
DELETE_MANY = "delete_many"
READS = frozenset({KBS, KB, USED, SPENT})

_KB = r"(?:knowledge[ -]?bases?|kbs?)"
_ENDS_KB = re.compile(rf"\s{_KB}$", re.I)
_THE = r"(?:the |my |our |this |a )?"
_LEAD = re.compile(
    r"^(?:(?:please|ok(?:ay)?|hey|now|then|and)[, ]+)*"
    r"(?:(?:can|could|would|will) you (?:please )?|i(?:'d| would)? (?:want|like|need)(?: you)? to "
    r"|let'?s |go ahead and )?(?:please )?",
    re.I,
)
_PERSON = r"(?P<person>[^\s@]+@[^\s@]+\.[^\s@,]+|group:[\w.-]+)"
_TARGET = r"(?P<target>https?://\S+|gdrive:\S*|git@\S+|(?:/|~/|\./|[A-Za-z]:\\)\S+)"
_DAYS = re.compile(r"\s+(?:for|lasting|that lasts) (\d{1,4}|a|one) (day|week|month)s?$", re.I)
_HOURS = {"hour": 1, "day": 24, "week": 168, "month": 720}
_VISIBLE = {
    "private": "private",
    "private to me": "private",
    "visible to everyone": "everyone",
    "open to everyone": "everyone",
    "public": "everyone",
    "members only": "members",
    "visible to members": "members",
    "visible to members only": "members",
    "visible to its owner": "owner",
    "owner only": "owner",
}
_SEEN = "|".join(sorted(_VISIBLE, key=len, reverse=True))


def _p(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.I | re.S)


_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        KBS,
        _p(
            rf"(?:show|list|see)(?: me)? (?:all )?{_THE}{_KB}(?: i have)?"
            rf"|(?:what|which) {_KB} (?:do i have|are there|can i use)"
            rf"|what are {_THE}{_KB}|{_THE}knowledge bases"
        ),
    ),
    (
        SPENT,
        _p(
            r"(?:show(?: me)? )?(?:what|how much) (?:did|has|does) (?:the |my )?agent(?:'s)? "
            r"(?:cost|costs|spend|spent)(?: (?:by|per|each|this) (?P<by>day|week|month))?"
        ),
    ),
    (
        USED,
        _p(
            r"(?:show(?: me)? |list |which are |what are )?(?:the |my )?"
            r"(?P<sort>most|least|never)[ -]used (?P<what>sources|documents|pages|files)"
            r"(?: (?:in|of|from) (?P<source>.+))?"
        ),
    ),
    (
        USED,
        _p(r"(?:which|what) (?P<what>sources|documents) are (?P<sort>never|not|least|most) used"),
    ),
    (USED, _p(r"(?:show(?: me)? )?(?:the )?(?:source )?usage(?: (?:of|for) (?P<source>.+))?")),
    (
        USED,
        _p(
            r"how (?:much|often) (?:is|was|are) (?:the )?(?:source )?(?P<source>.+?)"
            r" (?:being )?used"
        ),
    ),
    (
        SHOW_TO,
        _p(
            rf"(?:make|set) (?:the |my |our )?(?:(?P<said>{_KB}) )?(?P<kb>.+?) (?:to )?"
            rf"(?P<visibility>{_SEEN})"
        ),
    ),
    (
        CREATE,
        _p(
            r"(?:create|make|add|set up|start|form|open|build|spin up)(?: me| us)? (?:a |an |one )?"
            rf"(?:new )?(?P<kind>private |temporary |short-lived |members only )?(?:new )?{_KB}"
            r"(?:,? (?:called|named|for|about|on|:))? (?P<name>.+)"
        ),
    ),
    (
        CREATE,
        _p(rf"(?P<needs_name>(?:create|make|add|set up|start|form) (?:a |an )?(?:new )?{_KB})"),
    ),
    (RENAME, _p(rf"rename {_THE}(?:(?P<said>{_KB}) )?(?P<kb>.+?) (?:to|as) (?P<name>.+)")),
    (
        DESCRIBE,
        _p(
            r"(?:set|change|update) the description (?:of|for|on) "
            rf"{_THE}(?:(?P<said>{_KB}) )?(?P<kb>.+?) to (?P<description>.+)"
        ),
    ),
    (
        OWNER,
        _p(
            rf"(?:make|set) {_PERSON} (?:the |as (?:the )?)?owner (?:of|for) "
            rf"{_THE}(?:(?P<said>{_KB}) )?(?P<kb>.+)"
        ),
    ),
    (
        JOIN,
        _p(
            rf"(?:add|invite|let) {_PERSON} (?:to|into|use) "
            rf"{_THE}(?:(?P<said>{_KB}) )?(?P<kb>.+)"
        ),
    ),
    (JOIN, _p(rf"give {_PERSON} access to {_THE}(?:(?P<said>{_KB}) )?(?P<kb>.+)")),
    (
        LEAVE,
        _p(
            rf"(?:remove|take) {_PERSON} (?:from|out of|off) "
            rf"{_THE}(?:(?P<said>{_KB}) )?(?P<kb>.+)"
        ),
    ),
    (
        ADD_SOURCE,
        _p(
            rf"(?:add|index|include|register) (?:the |a )?(?:source |site |page |repo(?:sitory)? "
            rf"|folder |website )?{_TARGET}"
            rf"(?: (?:to|into|in) {_THE}(?:(?P<said>{_KB}) )?(?P<kb>.+))?"
        ),
    ),
    (
        COPY_SOURCE,
        _p(
            rf"copy (?:the )?source (?P<source>.+?)(?: from {_THE}(?:{_KB} )?(?P<origin>.+?))? "
            rf"(?:to|into) {_THE}(?:(?P<said>{_KB}) )?(?P<kb>.+)"
        ),
    ),
    (
        COPY,
        _p(
            rf"(?:copy|duplicate|clone) {_THE}(?:(?P<said>{_KB}) (?P<kb>.+?)|(?P<kb2>.+?)"
            rf"(?: (?P<said2>{_KB}))?) (?:to|as|into) (?:a )?(?:new )?(?:{_KB} )?"
            r"(?:called |named )?(?P<name>.+)"
        ),
    ),
    (
        MOVE_SOURCE,
        _p(
            r"move (?:the )?(?:source )?(?P<source>.+?)"
            rf"(?: from {_THE}(?:{_KB} )?(?P<origin>.+?))? "
            rf"(?:to|into) {_THE}(?:(?P<said>{_KB}) )?(?P<kb>.+)"
        ),
    ),
    (
        REMOVE_SOURCE,
        _p(
            r"(?:remove|delete|drop) (?:the )?source (?P<source>.+?)"
            rf"(?: (?:from|in) {_THE}(?:{_KB} )?(?P<kb>.+))?"
        ),
    ),
    (KEEP, _p(rf"keep {_THE}(?:(?P<said>{_KB}) )?(?P<kb>.+?) (?P<ever>forever|for good)")),
    (KEEP, _p(rf"keep {_THE}(?:(?P<said>{_KB}) )?(?P<kb>.+)")),
    (ARCHIVE, _p(rf"archive {_THE}(?:(?P<said>{_KB}) )?(?P<kb>.+)")),
    (
        RESTORE,
        _p(
            r"(?:restore|unarchive|bring back|cancel (?:the )?removal of) "
            rf"{_THE}(?:(?P<said>{_KB}) )?(?P<kb>.+)"
        ),
    ),
    (
        REMOVE,
        _p(rf"(?:remove|delete|get rid of|drop|erase) {_THE}(?:(?P<said>{_KB}) )?(?P<kb>.+)"),
    ),
    (
        SCHEDULE,
        _p(
            r"(?:sync|refresh|check|read|update) (?:the )?(?:source )?(?P<source>.+?) "
            r"(?P<every>hourly|daily|weekly|every (?:\d+ )?(?:hour|day|week|month)s?)"
        ),
    ),
    (
        STOP,
        _p(
            r"(?:stop|cancel) (?:the sync (?:of|for)|syncing|the) (?:the )?(?:source )?"
            r"(?P<source>.+?)(?: sync)?"
        ),
    ),
    (PAUSE, _p(r"pause (?:syncing )?(?:the )?(?:source )?(?P<source>.+)")),
    (RESUME, _p(r"(?:resume|unpause) (?:syncing )?(?:the )?(?:source )?(?P<source>.+)")),
    (
        SYNC,
        _p(
            r"(?:sync|refresh|re-?read|update|re-?index) (?:the )?(?:source )?"
            r"(?P<source>.+?)(?: now)?"
        ),
    ),
    (
        KB,
        _p(
            r"(?:show(?: me)?|describe|open|tell me about|what(?:'s| is) in) "
            rf"{_THE}(?P<said>{_KB}) (?P<kb>.+)"
        ),
    ),
)
_FROM = re.compile(rf"\s+(?:copied from|like|from) {_THE}(?:{_KB} )?(?P<from>.+)$", re.I)
_WITH = re.compile(r"\s+(?:with|from|using)(?: the)?(?: sources?)? (?P<targets>.+)$", re.I)
_ONE = re.compile(_TARGET, re.I)


@dataclass(frozen=True)
class Managed:
    do: str
    said_kind: bool
    values: dict[str, Any] = field(default_factory=dict)


def _clean(value: str) -> str:
    return value.strip().strip("\"'“”‘’").strip(" .!,;:")


def _days(text: str) -> tuple[str, int | None]:
    found = _DAYS.search(text)
    if not found:
        return text, None
    count = 1 if found[1].lower() in {"a", "one"} else int(found[1])
    return text[: found.start()], count * _HOURS[found[2].lower()] // 24


def _created(values: dict[str, Any]) -> dict[str, Any]:
    name, days = _days(values.pop("name"))
    kind = str(values.pop("kind", "") or "").strip().lower()
    targets = [found["target"].rstrip(",.") for found in _ONE.finditer(name)]
    if targets and (cut := _WITH.search(name)):
        name = name[: cut.start()]
        name, more = _days(name)
        days = days or more
    elif cut := _FROM.search(name):
        values["copy_from"] = _clean(cut["from"])
        name = name[: cut.start()]
    values.update(name=_clean(name), days=days, targets=targets)
    if kind in {"temporary", "short-lived"} and not days:
        values["days"] = 7
    if kind in {"private", "members only"}:
        values["visibility"] = _VISIBLE[kind]
    return values


def _hours(said: str) -> int:
    said = said.lower()
    if said in {"hourly", "daily", "weekly"}:
        return {"hourly": 1, "daily": 24, "weekly": 168}[said]
    found = re.search(r"(\d+)? ?(hour|day|week|month)", said)
    return int(found[1] or 1) * _HOURS[found[2]] if found else 24


def read(text: str) -> Managed | None:
    said = " ".join(str(text or "").replace("’", "'").split())
    if len(said) > 600:
        return None
    polite = _LEAD.match(said)
    plain = said[polite.end() :] if polite else said
    plain = plain.rstrip(" .!?")
    for do, pattern in _RULES:
        found = pattern.fullmatch(plain)
        if not found:
            continue
        held = {key: value for key, value in found.groupdict().items() if value}
        named = bool(held.pop("said", None) or held.pop("said2", None))
        if "kb2" in held:
            held["kb"] = held.pop("kb2")
        named = named or bool(_ENDS_KB.search(held.get("kb", "")))
        values: dict[str, Any] = {
            key: value if key == "target" else _clean(value) for key, value in held.items()
        }
        if do == CREATE:
            values = {"name": ""} if "needs_name" in values else _created(values)
            named = True
        elif do == KEEP:
            values.pop("ever", None)
            values["kb"], values["days"] = _days(values["kb"])
        elif do == SHOW_TO:
            values["visibility"] = _VISIBLE[values["visibility"].lower()]
        elif do == SCHEDULE:
            values["hours"] = _hours(values.pop("every"))
        elif do in (COPY_SOURCE, REMOVE_SOURCE):
            named = True
        return Managed(do, named, values)
    return None
