from __future__ import annotations

from datetime import UTC, datetime

import pytest

from pheasant.assistant import schedule_words
from pheasant.schedule_rule import BadRule, Rule, latest_due, next_after, sentence, upcoming

CHICAGO = "America/Chicago"
NOW = datetime(2026, 12, 28, 15, 0, tzinfo=UTC)


def _local(moment: datetime, tz: str = CHICAGO) -> str:
    from zoneinfo import ZoneInfo

    return moment.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M")


@pytest.mark.parametrize(
    ("text", "task", "says", "picked"),
    [
        (
            "Every weekday at 8, tell me what changed about refunds",
            "Tell me what changed about refunds",
            "Every weekday at 8:00 AM, Chicago time",
            False,
        ),
        (
            "tell me about open gaps every Monday and Thursday at 4:30 pm",
            "Tell me about open gaps",
            "Every Monday and Thursday at 4:30 PM, Chicago time",
            False,
        ),
        (
            "Summarize new filings daily",
            "Summarize new filings",
            "Every day at 8:00 AM, Chicago time",
            True,
        ),
        (
            "each evening list conflicts",
            "List conflicts",
            "Every day at 6:00 PM, Chicago time",
            False,
        ),
        ("every 3 hours check the status page", "Check the status page", "Every 3 hours", False),
        (
            "on the first of every month at noon, list expiring contracts",
            "List expiring contracts",
            "On the 1st of every month at 12:00 PM, Chicago time",
            False,
        ),
        (
            "tomorrow at 9am remind me what the board asked",
            "Remind me what the board asked",
            "Once, on Tuesday, December 29, 2026, at 9:00 AM, Chicago time",
            False,
        ),
        (
            "on January 5 at 17:00 summarize the audit",
            "Summarize the audit",
            "Once, on Tuesday, January 5, 2027, at 5:00 PM, Chicago time",
            False,
        ),
        (
            "every week, what did we decide?",
            "What did we decide?",
            "Every Monday at 8:00 AM, Chicago time",
            True,
        ),
    ],
)
def test_plain_words_become_one_rule_and_code_writes_the_sentence(text, task, says, picked):
    found = schedule_words.read(text, CHICAGO, NOW)
    assert (found.task, sentence(found.rule), found.picked) == (task, says, picked)


def test_a_place_to_post_is_read_and_kept_out_of_the_task():
    found = schedule_words.read(
        "Every Friday at 3 pm, list open refunds and post it in #support", CHICAGO, NOW
    )
    assert (found.task, found.place) == ("List open refunds", "#support")


def test_what_names_no_time_is_not_a_schedule_and_minutes_are_refused():
    assert schedule_words.read("What changed about refunds?", CHICAGO, NOW) is None
    with pytest.raises(BadRule, match="once an hour at most"):
        schedule_words.read("every 5 minutes check the page", CHICAGO, NOW)


@pytest.mark.parametrize(
    ("text", "asks"),
    [
        ("Every weekday at 8, tell me what changed about refunds", True),
        ("Every morning summarize new filings", True),
        ("List open gaps every Monday at 9", True),
        ("Remind me tomorrow at 9am to check the audit", True),
        ("Send me a summary weekly", True),
        ("What is the daily limit?", False),
        ("Show me the daily limit", False),
        ("Who is on call every weekend?", False),
        ("Which jobs run every day at 8?", False),
        ("What happened on January 5?", False),
        ("Every company in the catalog has a page, right?", False),
    ],
)
def test_only_an_ask_for_later_work_opens_the_card(text, asks):
    assert schedule_words.asks(text) is asks


def test_a_task_keeps_its_hour_when_the_clocks_change():
    rule = Rule("day", "08:00", CHICAGO)
    before = datetime(2027, 3, 13, 0, 0, tzinfo=UTC)
    assert [_local(due) for due in upcoming(rule, before)] == [
        "2027-03-13 08:00",
        "2027-03-14 08:00",
        "2027-03-15 08:00",
    ]
    assert [due.hour for due in upcoming(rule, before)] == [14, 13, 13]


def test_an_hour_the_clocks_skip_runs_once_just_after():
    due = upcoming(Rule("day", "02:30", CHICAGO), datetime(2027, 3, 13, 12, 0, tzinfo=UTC))
    assert [_local(moment) for moment in due] == [
        "2027-03-14 03:30",
        "2027-03-15 02:30",
        "2027-03-16 02:30",
    ]


def test_an_hour_the_clocks_repeat_runs_once():
    due = upcoming(Rule("day", "01:30", CHICAGO), datetime(2027, 11, 6, 12, 0, tzinfo=UTC), 2)
    assert [_local(moment) for moment in due] == ["2027-11-07 01:30", "2027-11-08 01:30"]
    assert due[0] == datetime(2027, 11, 7, 6, 30, tzinfo=UTC)


def test_the_31st_falls_on_the_last_day_of_a_short_month():
    due = upcoming(Rule("month", "09:00", "UTC", day=31), datetime(2027, 1, 31, 10, tzinfo=UTC))
    assert [moment.day for moment in due] == [28, 31, 30]


def test_after_downtime_only_the_newest_missed_run_is_due():
    rule = Rule("day", "08:00", "UTC")
    first = datetime(2026, 12, 20, 8, tzinfo=UTC)
    due, missed = latest_due(rule, first, datetime(2026, 12, 28, 9, tzinfo=UTC))
    assert (due, missed) == (datetime(2026, 12, 28, 8, tzinfo=UTC), 8)
    hourly = Rule("hours", "00:15", "UTC", hours=6)
    start = next_after(hourly, first)
    due, missed = latest_due(hourly, start, datetime(2026, 12, 28, 9, tzinfo=UTC))
    assert due == datetime(2026, 12, 28, 6, 15, tzinfo=UTC) and missed > 20


def test_a_once_rule_is_over_after_its_day():
    rule = Rule("once", "08:00", "UTC", date="2026-12-29")
    assert upcoming(rule, NOW) == [datetime(2026, 12, 29, 8, tzinfo=UTC)]
    assert next_after(rule, datetime(2026, 12, 29, 8, tzinfo=UTC)) is None


@pytest.mark.parametrize(
    "values",
    [
        {"every": "minute"},
        {"every": "day", "time": "25:00"},
        {"every": "day", "tz": "Mars/Base"},
        {"every": "week"},
        {"every": "hours", "hours": 0},
        {"every": "once"},
    ],
)
def test_a_rule_that_cannot_run_is_refused(values):
    with pytest.raises(BadRule):
        Rule(**values)


def test_a_model_only_reads_words_and_a_bad_reply_is_dropped():
    class Model:
        def __init__(self, reply):
            self.reply = reply

        def try_complete(self, *_args, **_options):
            return self.reply

    good = Model('{"task": "list gaps", "every": "week", "days": [4], "time": null}')
    found = schedule_words.read_with_model("list gaps before the weekend", CHICAGO, NOW, good)
    assert (found.picked, sentence(found.rule)) == (True, "Every Friday at 8:00 AM, Chicago time")
    for reply in (None, "no", '{"every": null}', '{"task": "x", "every": "second"}'):
        assert schedule_words.read_with_model("x", CHICAGO, NOW, Model(reply)) is None
