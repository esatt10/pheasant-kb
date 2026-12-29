from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pheasant import schedule_events as events
from pheasant.schedule_rule import (
    DAY,
    DAYS,
    EVENT,
    HOURS,
    MONTH,
    ONCE,
    WEEK,
    WEEKDAYS,
    BadRule,
    Rule,
)
from pheasant.schedule_rule import from_dict as rule_from

MORNING, EVENING = "08:00", "18:00"
_DAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?"
_DAYS = rf"{_DAY}(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+){_DAY})*"
_MONTHS = (
    *("january", "february", "march", "april", "may", "june", "july", "august"),
    *("september", "october", "november", "december"),
)
_CLOCK = re.compile(
    r"\b(?:at|by)\s+(?:(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<half>a\.?m\b\.?|p\.?m\b\.?)?"
    r"|(?P<name>noon|midnight))(?:\s+(?:o'?clock|in the (?P<part>morning|afternoon|evening)))?",
    re.I,
)
_WHEN = (
    ("minutes", re.compile(r"\bevery\s+(?:\d+\s+|few\s+)?minutes?\b", re.I)),
    (
        "hours",
        re.compile(r"\b(?:every\s+(?:(?P<n>\d{1,2})\s+hours|(?:other\s+)?hour)|hourly)\b", re.I),
    ),
    (
        "weekdays",
        re.compile(
            r"\b(?:every|each)\s+(?:week\s?day|work(?:ing)?\s?day)s?(?:\s+(?P<part>morning|afternoon|evening))?\b|\b(?:on\s+)?week\s?days\b",
            re.I,
        ),
    ),
    (
        "days",
        re.compile(
            rf"\b(?:(?:every|each|weekly\s+on|on)\s+)(?P<days>{_DAYS})(?:\s+(?P<part>mornings?|afternoons?|evenings?|nights?))?\b",
            re.I,
        ),
    ),
    (
        "month",
        re.compile(
            r"\b(?:(?:on\s+)?(?:the\s+)?(?P<nth>\d{1,2}(?:st|nd|rd|th)|first|last)(?:\s+day)?\s+of\s+(?:every|each|the)\s+month|(?:every|each)\s+month(?:\s+on\s+the\s+(?P<nth2>\d{1,2})(?:st|nd|rd|th))?|monthly)\b",
            re.I,
        ),
    ),
    ("week", re.compile(r"\b(?:every|each)\s+week\b|\bweekly\b", re.I)),
    (
        "day",
        re.compile(
            r"\b(?:every|each)\s+(?P<part>day|morning|afternoon|evening|night)\b|\bdaily\b|\bnightly\b",
            re.I,
        ),
    ),
    (
        "tomorrow",
        re.compile(r"\btomorrow(?:\s+(?P<part>morning|afternoon|evening|night))?\b", re.I),
    ),
    (
        "date",
        re.compile(
            rf"\b(?:on\s+)?(?P<month>{'|'.join(_MONTHS)})\s+(?P<dom>\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(?P<year>\d{{4}}))?\b",
            re.I,
        ),
    ),
    ("iso", re.compile(r"\b(?:on\s+)?(?P<iso>\d{4}-\d{2}-\d{2})\b", re.I)),
)
_PLACE = re.compile(
    r"[,;]?\s*(?:and\s+)?(?:post|send|share)\s+(?:it|that|them|the (?:answer|result)s?)?\s*"
    r"(?:in|to|on)\s+(?P<place>#[\w-]+)",
    re.I,
)
_QUIET = re.compile(
    r"[,.;]?\s*(?:and\s+)?(?:skip it|stay quiet|say nothing|don'?t tell me)\s+if\s+"
    r"(?:nothing|there(?:'s| is) nothing)(?:\s+(?:did|changed|new|has changed))*",
    re.I,
)
_PARTS = {"morning": MORNING, "afternoon": "13:00", "evening": EVENING, "night": "20:00"}
SYSTEM = (
    "You turn a request into a schedule. Reply with JSON only: "
    '{"task": what to do each time, in the person\'s words without the timing, '
    '"every": "hours"|"day"|"week"|"month"|"once"|"event", "hours": 1-23, '
    '"days": [0 for Monday to 6 for Sunday], "day": 1-31, "date": "YYYY-MM-DD" for once, '
    '"time": "HH:MM" or null when the person named no hour, '
    '"on": for "event" only, one of '
    + "|".join(f'"{name}"' for name in events.EVENTS)
    + ', "about": the source an event is about, or null}. '
    'Reply {"every": null} when it asks for no time at all.'
)


@dataclass(frozen=True)
class Read:
    task: str
    rule: Rule
    picked: bool = False
    place: str = ""
    by: str = "words"


_VERB = re.compile(
    r"(?:please\s+)?(?:tell|send|give|show|list|find|check|summari[sz]e|compare|write|remind|post|"
    r"share|watch|look|report|prepare|draft|sync|pause|resume|add|remove|delete|archive|restore|"
    r"rename|copy|move|create|describe|refresh|update|keep)\b",
    re.I,
)
_REPEATS = re.compile(r"(?:every|each|hourly|daily|nightly|weekly|monthly|on)\b", re.I)


def asks(text: str) -> bool:
    text = " ".join(str(text or "").split())
    if _waits(text) is not None:
        return True
    if (missed := events.nothing(text)) is not None and any(
        pattern.search(missed.rest) for _name, pattern in _WHEN
    ):
        return True
    found = next((hit for _name, pattern in _WHEN if (hit := pattern.search(text))), None)
    if found is None:
        return False
    after = text[found.end() :].lstrip()
    if found.start() == 0:
        clock = _CLOCK.match(after)
        rest = after[clock.end() :].lstrip() if clock else after
        return rest.startswith(",") or bool(_VERB.match(rest))
    if not _VERB.match(text):
        return False
    ends = not after.strip(" .!") or bool(_CLOCK.match(after)) or after.startswith((",", "and "))
    return ends and (bool(_REPEATS.match(found.group(0))) or text.lower().startswith("remind"))


def _waits(text: str) -> events.Said | None:
    said = events.read(text)
    if said is None or not _VERB.match(said.rest):
        return None
    leads = not _VERB.match(text)
    if leads or not any(pattern.search(said.rest) for _name, pattern in _WHEN):
        return said
    return None


def _clock(text: str) -> tuple[str | None, str]:
    found = _CLOCK.search(text)
    if found is None:
        return None, text
    rest = text[: found.start()] + " " + text[found.end() :]
    if found["name"]:
        return "12:00" if found["name"].lower() == "noon" else "00:00", rest
    hour, minute = int(found["h"]), int(found["m"] or 0)
    half = (found["half"] or "").lower()[:1] or (
        {"morning": "a", "afternoon": "p", "evening": "p"}.get((found["part"] or "").lower(), "")
    )
    if half == "p" and hour < 12:
        hour += 12
    elif half == "a" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        raise BadRule(f"{found.group(0).strip()} is not a time of day")
    return f"{hour:02d}:{minute:02d}", rest


def read(text: str, tz: str, now: datetime) -> Read | None:
    text = _QUIET.sub("", " ".join(str(text or "").split()))
    where = _PLACE.search(text)
    if where:
        text = text[: where.start()] + " " + text[where.end() :]
    if (said := _waits(text.strip())) is not None:
        rule = Rule(EVENT, tz=tz, on=said.name, about=said.about)
        return Read(_task(said.rest), rule, False, where["place"] if where else "")
    if (missed := events.nothing(text)) is not None:
        found = read(missed.rest, tz, now)
        if found is None:
            return None
        rule = replace(found.rule, unless=missed.name, about=missed.about)
        return replace(found, rule=rule, place=where["place"] if where else "")
    hits = ((name, pattern.search(text)) for name, pattern in _WHEN)
    name, found = next((hit for hit in hits if hit[1] is not None), ("", None))
    if found is None:
        return None
    if name == "minutes":
        raise BadRule("a task runs once an hour at most; say how many hours apart")
    rest = text[: found.start()] + " " + text[found.end() :]
    at, rest = _clock(rest)
    groups = found.groupdict()
    part = _PARTS.get((groups.get("part") or "").lower().rstrip("s"))
    if "nightly" in found.group(0).lower():
        part = _PARTS["night"]
    rule = _rule(name, found, tz, now, at or part or MORNING)
    picked = at is None and part is None and name != "hours"
    return Read(_task(rest), rule, picked, where["place"] if where else "")


def _rule(name: str, found: re.Match[str], tz: str, now: datetime, at: str) -> Rule:
    if name == "hours":
        other = "other" in found.group(0).lower()
        return Rule(HOURS, "00:00", tz, hours=2 if other else int(found["n"] or 1))
    if name == "weekdays":
        return Rule(WEEK, at, tz, days=WEEKDAYS)
    if name == "days":
        said = found["days"].lower()
        days = tuple(n for n, day in enumerate(DAYS) if day.lower() in said)
        if re.match(r"on\b", found.group(0), re.I) and not said.endswith("s") and len(days) == 1:
            today = now.astimezone(ZoneInfo(tz)).date()
            ahead = (days[0] - today.weekday()) % 7 or 7
            return Rule(ONCE, at, tz, date=(today + timedelta(days=ahead)).isoformat())
        return Rule(WEEK, at, tz, days=days)
    if name == "week":
        return Rule(WEEK, at, tz, days=(0,))
    if name == "day":
        return Rule(DAY, at, tz)
    if name == "month":
        nth = (found["nth"] or found["nth2"] or "1").lower()
        day = {"first": 1, "last": 31}.get(nth) or int(re.sub(r"\D", "", nth) or 1)
        return Rule(MONTH, at, tz, day=day)
    today = now.astimezone(ZoneInfo(tz)).date()
    if name == "tomorrow":
        return Rule(ONCE, at, tz, date=(today + timedelta(days=1)).isoformat())
    if name == "iso":
        return Rule(ONCE, at, tz, date=found["iso"])
    month = _MONTHS.index(found["month"].lower()) + 1
    year = int(found["year"] or today.year)
    if not found["year"] and (month, int(found["dom"])) < (today.month, today.day):
        year += 1
    return Rule(ONCE, at, tz, date=f"{year}-{month:02d}-{int(found['dom']):02d}")


def _task(text: str) -> str:
    text = " ".join(text.split())
    text = re.sub(r"\s+([,.;!?])", r"\1", text).strip(" ,;")
    text = re.sub(r"^(?:please|and|then|can you|could you|i want you to)\s+", "", text, flags=re.I)
    return (text[:1].upper() + text[1:]).strip()


def read_with_model(text: str, tz: str, now: datetime, llm: Any) -> Read | None:
    today = now.astimezone(ZoneInfo(tz)).strftime("%A, %Y-%m-%d")
    raw = llm.try_complete(SYSTEM, f"Today is {today}.\n\n{text[:2000]}", max_output_tokens=300)
    found = re.search(r"\{.*\}", raw or "", re.S)
    if found is None:
        return None
    try:
        values = json.loads(found.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(values, dict) or not values.get("every") or not values.get("task"):
        return None
    picked = not values.get("time") and values["every"] != EVENT
    if values["every"] != EVENT:
        values = {name: value for name, value in values.items() if name not in ("on", "about")}
    try:
        rule = rule_from({**values, "time": values.get("time") or MORNING, "tz": tz})
    except (BadRule, TypeError, ValueError):
        return None
    where = _PLACE.search(text)
    return Read(_task(str(values["task"])), rule, picked, where["place"] if where else "", "model")
