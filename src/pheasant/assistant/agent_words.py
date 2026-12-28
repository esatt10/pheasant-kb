from __future__ import annotations

import re
from dataclasses import dataclass

HELP, STATUS, READY, CAUGHT_UP, LOG = "help", "status", "ready", "digest", "log"
TASKS, RESULTS, FINDINGS, LIMITS = "tasks", "results", "findings", "limits"
PAUSE, RESUME, ON, OFF = "pause", "resume", "on", "off"
USE, NOT_USEFUL = "use", "not_useful"
CHANGES = frozenset({RESUME, ON, OFF, USE, NOT_USEFUL})

CODE = re.compile(r"[0-9a-f]{8}\.\d+\.[0-9a-f]{8}")
_ME = r"(?: (?:for me|for now|now|today|right now|please|yet|so far))*"
_YOU = r"(?:the agent|agent|yourself|yourself from working|preparing(?: work)?(?: for me)?|work)"
_SAID = (
    (HELP, r"help|what can (?:you|i) (?:do|ask|say)(?: here)?|how (?:does this|do you) work"),
    (
        STATUS,
        r"status|are you (?:on|there|running|working|paused)"
        r"|what are you (?:doing|working on|up to)"
        r"|what(?:'s| is) (?:running|happening)|how are you(?: doing)?",
    ),
    (
        READY,
        r"ready|what(?:'s| is) ready|(?:do you have |have you got )?anything (?:ready|new|waiting)?"
        r"|show(?: me)? what(?:'s| is| you have) ready|what (?:have|did) you prepared?"
        r"|what needs (?:me|my attention)|what(?:'s| is) waiting",
    ),
    (
        CAUGHT_UP,
        r"digest|(?:show(?: me)? )?(?:the|my) digest|catch me up|what did i miss"
        r"|what(?:'s| is) new",
    ),
    (
        LOG,
        r"log|(?:show(?: me)? )?(?:the|your) log|what did you (?:skip|leave out|ignore|not show me)"
        r"|why (?:are|were) you (?:so )?quiet",
    ),
    (
        TASKS,
        r"tasks|schedules?|(?:show(?: me)? |list )?(?:my|the) (?:scheduled )?(?:tasks|schedules?)"
        r"|(?:show(?: me)? |list )?(?:my )?scheduled tasks|what(?:'s| is) scheduled",
    ),
    (
        RESULTS,
        r"results|(?:show(?: me)? )?(?:the |my )?(?:latest|last|newest) results?"
        r"|what did (?:my|the) (?:scheduled )?tasks find",
    ),
    (
        FINDINGS,
        r"findings|(?:show(?: me)? )?(?:the |new )?findings"
        r"|what did (?:the )?(?:other )?agents (?:learn|find)",
    ),
    (
        LIMITS,
        r"limits|(?:show(?: me)? )?(?:the |my |your )?limits|budget"
        r"|(?:how much|what) (?:have|did) you spen[dt]|what do you cost",
    ),
    (PAUSE, rf"pause(?: {_YOU})?|stop(?: {_YOU})?|be quiet"),
    (RESUME, rf"resume(?: {_YOU})?|unpause(?: {_YOU})?|carry on|start again"),
    (ON, r"turn (?:yourself |the agent |it )?on|switch (?:yourself |the agent )?on|prepare work"),
    (OFF, r"turn (?:yourself |the agent |it )?off|switch (?:yourself |the agent )?off"),
)
_WORDS = tuple((name, re.compile(rf"(?:please )?(?:{said}){_ME}")) for name, said in _SAID)
_ACT = re.compile(rf"(use|not useful|skip) ({CODE.pattern})")


@dataclass(frozen=True)
class Heard:
    intent: str
    code: str = ""


def read(text: str) -> Heard | None:
    said = " ".join(str(text or "").lower().replace("’", "'").split()).strip(" .!?")
    acted = _ACT.fullmatch(said)
    if acted:
        return Heard(USE if acted[1] == "use" else NOT_USEFUL, acted[2])
    for name, pattern in _WORDS:
        if pattern.fullmatch(said):
            return Heard(name)
    return None
