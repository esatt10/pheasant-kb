from __future__ import annotations

import re
from dataclasses import dataclass

ADDED, CHANGED, REMOVED, ANY = "added", "changed", "removed", "touched"
ANSWER, CONFLICT, GAP, FINDING, DRAFT = "answer", "conflict", "gap", "finding", "draft"
SCHEDULE, SYNC_FAILED, SYNC_BACK = "schedule", "sync_failed", "sync_recovered"
SPENDING, EXPIRING = "spending", "expiring"


@dataclass(frozen=True)
class Event:
    name: str
    says: str
    kinds: tuple[str, ...] = ()
    about: str = ""
    anywhere: str = ""


SOURCE, WATCH, TASK = "source", "watch", "task"
_FEED = (
    Event(ADDED, "a document is added to {about}", ("document.added",), SOURCE),
    Event(CHANGED, "a document changes in {about}", ("document.changed",), SOURCE),
    Event(REMOVED, "a document is removed from {about}", ("document.removed",), SOURCE),
    Event(
        ANY,
        "anything changes in {about}",
        ("document.added", "document.changed", "document.removed"),
        SOURCE,
    ),
    Event(SYNC_FAILED, "a sync of {about} fails", ("sync.failed",), SOURCE),
    Event(SYNC_BACK, "{about} syncs again after a failure", ("sync.recovered",), SOURCE),
    Event(ANSWER, "a watched answer changes", ("watch.changed",)),
    Event(CONFLICT, "two sources disagree", ("conflict.found",)),
    Event(GAP, "a question finds no answer", ("gap.updated",)),
    Event(FINDING, "a finding waits for a decision", ("finding.proposed",)),
    Event(DRAFT, "a draft goes out of date", ("draft.stale",)),
    Event(SCHEDULE, "another of your schedules finishes", ("schedule.due",)),
    Event(SPENDING, "spending nears the month's limit"),
    Event(EXPIRING, "a knowledge base is about to expire"),
)
EVENTS = {one.name: one for one in _FEED}
DOCUMENTS = frozenset({ADDED, CHANGED, REMOVED, ANY})
ABOUT_A_SOURCE = frozenset(one.name for one in _FEED if one.about == SOURCE)
LOOKED_UP = frozenset({SPENDING, EXPIRING})
KINDS = tuple(sorted({kind for one in _FEED for kind in one.kinds}))
EVERYWHERE = "this knowledge base"


def says(name: str, about: str = "") -> str:
    return EVENTS[name].says.format(about=about.rpartition("~")[2] or EVERYWHERE)


def missed(name: str, about: str = "") -> str:
    where = about.rpartition("~")[2] or EVERYWHERE
    happened = {ADDED: "added to", REMOVED: "removed from"}.get(name, "changed in")
    return f"only if nothing was {happened} {where} since the last time"


_DOCS = r"(?:an?\s+|any\s+|the\s+)?(?:new\s+)?(?:documents?|pages?|files?|anything|something)"
_IS = r"(?:is|are|gets?|has been|have been|was|were)"
_ABOUT = r"(?P<about>[^,;]+?)"
_CLAUSES = tuple(
    (name, re.compile(rf"{pattern}$", re.I))
    for name, pattern in (
        (ADDED, rf"{_DOCS}\s+(?:new\s+)?(?:{_IS}\s+)?(?:added|arrives?)\s+(?:to|in)\s+{_ABOUT}"),
        (REMOVED, rf"{_DOCS}\s+(?:{_IS}\s+)?(?:removed|deleted)\s+(?:from|in)\s+{_ABOUT}"),
        (CHANGED, rf"{_DOCS}\s+(?:{_IS}\s+)?(?:changes?|changed|edited)\s+in\s+{_ABOUT}"),
        (CHANGED, rf"{_DOCS}\s+in\s+{_ABOUT}\s+(?:{_IS}\s+)?(?:changes?|changed|edited)"),
        (SYNC_FAILED, rf"(?:a|the)\s+sync\s+of\s+{_ABOUT}\s+fails"),
        (SYNC_FAILED, rf"{_ABOUT}\s+(?:fails\s+to\s+sync|stops\s+syncing)"),
        (SYNC_BACK, rf"{_ABOUT}\s+(?:syncs\s+again|recovers)(?:\s+after\s+a\s+failure)?"),
        (ANSWER, r"(?:a|the|my|any)\s+watched\s+(?:question|answer)s?\s+changes?"),
        (CONFLICT, r"(?:(?:two\s+)?sources\s+disagree|a\s+(?:conflict|disagreement)\s+is\s+found)"),
        (GAP, r"a\s+(?:question\s+finds\s+no\s+answer|(?:knowledge\s+)?gap\s+is\s+found)"),
        (FINDING, r"a\s+(?:new\s+)?finding\s+(?:waits(?:\s+for\s+a\s+decision)?|arrives|comes in)"),
        (DRAFT, r"(?:a|my)\s+draft\s+(?:goes|is|gets)\s+(?:stale|out\s+of\s+date)"),
        (SCHEDULE, r"another\s+(?:of\s+my\s+)?(?:schedules?|tasks?)\s+finish(?:es)?"),
        (
            SPENDING,
            r"(?:my\s+|our\s+|the\s+)?spending\s+(?:nears|reaches|passes)\s+(?:the|its|our).*",
        ),
        (EXPIRING, r"a\s+knowledge\s+base\s+(?:is\s+about\s+to\s+expire|expires\s+soon)"),
        (ANY, rf"{_ABOUT}\s+changes"),
    )
)
_START = re.compile(
    r"^(?:please\s+)?(?:when(?:ever)?|as\s+soon\s+as|(?:each|every)\s+time)\s+"
    r"(?P<clause>[^,]+?)\s*,\s*(?:then\s+)?(?P<task>.+)$",
    re.I | re.S,
)
_END = re.compile(
    r"^(?P<task>.+?)\s*,?\s+(?:when(?:ever)?|as\s+soon\s+as|(?:each|every)\s+time)\s+"
    r"(?P<clause>[^,]+?)\s*[.!]?$",
    re.I | re.S,
)
_NOTHING = re.compile(
    r"\bif\s+(?:nothing|no\s+(?:new\s+)?(?:documents?|pages?|files?))\s+(?:new\s+)?"
    r"(?:(?:is|was|were|has\s+been|have\s+been)\s+)?(?P<how>added\s+to|changed\s+in|removed\s+from)"
    r"\s+(?P<about>.+?)(?=\s+(?:by|at|on|every|each)\b|\s*,|\s*$)",
    re.I,
)
_HOW = {"added": ADDED, "changed": ANY, "removed": REMOVED}
_ALL = re.compile(r"^(?:here|this|it|this\s+(?:knowledge\s+base|kb)|the\s+knowledge\s+base)$", re.I)


@dataclass(frozen=True)
class Said:
    name: str
    about: str
    rest: str


def _about(text: str) -> str:
    said = re.sub(r"^(?:the\s+)?(?:source\s+)?|\s+source$", "", text.strip(), flags=re.I)
    return "" if _ALL.match(text.strip()) else said.strip(" .\"'“”")


def clause(text: str) -> tuple[str, str] | None:
    for name, pattern in _CLAUSES:
        if found := pattern.fullmatch(text.strip()):
            return name, _about(found.groupdict().get("about") or "")
    return None


def read(text: str) -> Said | None:
    for pattern in (_START, _END):
        found = pattern.match(text)
        if found and (heard := clause(found["clause"])):
            return Said(*heard, found["task"].strip())
    return None


def nothing(text: str) -> Said | None:
    found = _NOTHING.search(text)
    if found is None:
        return None
    rest = f"{text[: found.start()]} {text[found.end() :]}"
    return Said(_HOW[found["how"].split()[0].lower()], _about(found["about"]), rest)
