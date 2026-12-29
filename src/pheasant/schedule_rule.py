from __future__ import annotations

import calendar
import re
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pheasant import schedule_events as events

HOURS, DAY, WEEK, MONTH, ONCE = "hours", "day", "week", "month", "once"
EVENT = "event"
KINDS = (HOURS, DAY, WEEK, MONTH, ONCE, EVENT)
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
WEEKDAYS = (0, 1, 2, 3, 4)
SEARCH_DAYS = 800


class BadRule(ValueError): ...


@dataclass(frozen=True)
class Rule:
    every: str
    time: str = "08:00"
    tz: str = "UTC"
    hours: int = 1
    days: tuple[int, ...] = ()
    day: int = 1
    date: str = ""
    on: str = ""
    about: str = ""
    unless: str = ""

    def __post_init__(self) -> None:
        if self.every not in KINDS:
            raise BadRule(f"every must be one of {', '.join(KINDS)}")
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", self.time):
            raise BadRule("time must be HH:MM, from 00:00 to 23:59")
        try:
            ZoneInfo(self.tz)
        except (KeyError, ValueError, OSError) as exc:
            raise BadRule(
                f"unknown time zone {self.tz!r}; use a name such as Europe/Paris"
            ) from exc
        if self.every == HOURS and not 1 <= self.hours <= 23:
            raise BadRule("a task runs once an hour at most, and at least once a day")
        if self.every == WEEK and (not self.days or not set(self.days) <= set(range(7))):
            raise BadRule("name at least one day of the week")
        if self.every == MONTH and not 1 <= self.day <= 31:
            raise BadRule("the day of the month must be from 1 to 31")
        if self.every == ONCE:
            try:
                date.fromisoformat(self.date)
            except ValueError as exc:
                raise BadRule("a task that runs once needs a date") from exc
        if (self.every == EVENT) != bool(self.on) or (self.on and self.on not in events.EVENTS):
            raise BadRule(f"on must be one of {', '.join(events.EVENTS)}")
        if self.unless and (self.every in (EVENT, ONCE) or self.unless not in events.DOCUMENTS):
            raise BadRule(f"unless must be one of {', '.join(sorted(events.DOCUMENTS))}")
        if self.about and (self.on or self.unless) not in events.ABOUT_A_SOURCE:
            raise BadRule("only an event about documents or syncs names a source")

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "days": list(self.days)}


def from_dict(values: dict[str, Any]) -> Rule:
    known = {
        name: values[name] for name in Rule.__dataclass_fields__ if values.get(name) is not None
    }
    if "days" in known:
        known["days"] = tuple(sorted({int(day) for day in known["days"]}))
    for name in ("hours", "day"):
        if name in known:
            known[name] = int(known[name])
    try:
        return Rule(**known)
    except TypeError as exc:
        raise BadRule(str(exc)) from exc


def _at(rule: Rule, on: date) -> datetime:
    hour, minute = (int(part) for part in rule.time.split(":"))
    local = datetime(on.year, on.month, on.day, hour, minute, tzinfo=ZoneInfo(rule.tz))
    return local.astimezone(UTC)


def _runs_on(rule: Rule, on: date) -> bool:
    if rule.every == DAY:
        return True
    if rule.every == WEEK:
        return on.weekday() in rule.days
    last = calendar.monthrange(on.year, on.month)[1]
    return on.day == min(rule.day, last)


def next_after(rule: Rule, moment: datetime) -> datetime | None:
    moment = moment.astimezone(UTC)
    if rule.every == EVENT:
        return None
    if rule.every == ONCE:
        due = _at(rule, date.fromisoformat(rule.date))
        return due if due > moment else None
    if rule.every == HOURS:
        minutes = int(rule.time.split(":")[1])
        start = datetime(2026, 1, 1, int(rule.time.split(":")[0]) % rule.hours, minutes, tzinfo=UTC)
        step = timedelta(hours=rule.hours)
        return start + ((moment - start) // step + 1) * step
    today = moment.astimezone(ZoneInfo(rule.tz)).date()
    for ahead in range(-1, SEARCH_DAYS):
        on = today + timedelta(days=ahead)
        if _runs_on(rule, on) and (due := _at(rule, on)) > moment:
            return due
    return None


def upcoming(rule: Rule, moment: datetime, count: int = 3) -> list[datetime]:
    found: list[datetime] = []
    while len(found) < count:
        due = next_after(rule, found[-1] if found else moment)
        if due is None:
            break
        found.append(due)
    return found


def latest_due(rule: Rule, first: datetime, now: datetime) -> tuple[datetime, int]:
    due, missed = first, 0
    if rule.every == EVENT:
        return due, 0
    if rule.every == HOURS:
        missed = max(0, int((now - first) / timedelta(hours=rule.hours)))
        return first + missed * timedelta(hours=rule.hours), missed
    while (after := next_after(rule, due)) is not None and after <= now:
        due, missed = after, missed + 1
    return due, missed


def a_month(rule: Rule) -> float:
    if rule.every == EVENT:
        return 0
    if rule.every == HOURS:
        return round(30 * 24 / rule.hours)
    return {DAY: 30, WEEK: round(len(rule.days) * 30 / 7), MONTH: 1, ONCE: 1}[rule.every]


def clock(rule: Rule) -> str:
    hour, minute = (int(part) for part in rule.time.split(":"))
    return f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


def place(rule: Rule) -> str:
    return "UTC" if rule.tz == "UTC" else f"{rule.tz.rsplit('/', 1)[-1].replace('_', ' ')} time"


def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _nth(day: int) -> str:
    ending = "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{ending}"


def sentence(rule: Rule) -> str:
    if rule.every == EVENT:
        return f"When {events.says(rule.on, rule.about)}"
    if rule.unless:
        return f"{_clocked(rule)}, {events.missed(rule.unless, rule.about)}"
    return _clocked(rule)


def _clocked(rule: Rule) -> str:
    at = f"at {clock(rule)}, {place(rule)}"
    if rule.every == HOURS:
        past = int(rule.time.split(":")[1])
        when = f", at {past} minutes past" if past else ""
        return f"Every hour{when}" if rule.hours == 1 else f"Every {rule.hours} hours{when}"
    if rule.every == DAY:
        return f"Every day {at}"
    if rule.every == WEEK:
        if rule.days == WEEKDAYS:
            return f"Every weekday {at}"
        return f"Every {_listed([DAYS[day] for day in rule.days])} {at}"
    if rule.every == MONTH:
        short = " (or the last day of a shorter month)" if rule.day > 28 else ""
        return f"On the {_nth(rule.day)} of every month{short} {at}"
    on = date.fromisoformat(rule.date)
    return f"Once, on {DAYS[on.weekday()]}, {on.strftime('%B')} {on.day}, {on.year}, {at}"
