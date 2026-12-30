from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pheasant.assistant import agent_words as words
from pheasant.persistence import run_store
from pheasant.services import (
    agent_scope,
    agent_settings,
    kb_scope,
    prepared,
    schedules,
)

if TYPE_CHECKING:
    from pheasant.services.agent_talk import Talk

SHOWN = 5


CAN_DO = (
    "Talk to me in plain words. I can:\n\n"
    "- **Look around for you**: *What is in each of my knowledge bases?*, *Which sources failed "
    "to sync?*, *What could nobody answer this month?* I look now and tell you what I found.\n"
    "- **Answer a question** from your sources, with the pages I used. Ask for a table, steps, "
    "code or a diagram and you get one.\n"
    "- **Fix a wrong answer**: say what is right, such as *That's wrong, it is 500*. You check it, "
    "and answers use it from then on. You can undo it.\n"
    "{manage}\n"
    "- **Do something later or again**: *Every weekday at 8, tell me what changed in the refund "
    "docs*. You check it before it starts.\n"
    "- **Show what I prepared** for you: *What's ready?* or *Catch me up*. Nothing is used until "
    "you say so.\n"
    "- **Show results** of your scheduled tasks: *Latest results*.\n"
    "- **Show what other agents learned**, for a person to confirm: *Findings*.\n"
    "- **Stop or start**: *Pause*, *Resume*. *Limits* says what I may spend.\n\n"
    "I never send, change or delete anything until you confirm the card I show you."
)


MANAGE_ALL = (
    "- **Manage knowledge bases and sources**: *Create a knowledge base called Q3 launch*, *Add "
    "https://example.com to Q3 launch*, *Archive Q3 launch*, *Most used sources*."
)


MANAGE_HERE = (
    "- **Manage this knowledge base**: *Add https://example.com*, *Sync handbook*, *Rename this "
    "to Autumn launch*, *Most used sources*. The Agent tab works in all your knowledge bases."
)


PERSON_ONLY = "Only the person can do that, in the chat or in a direct message."


def _tag(held: dict[str, Any]) -> dict[str, str]:
    return {key: held[key] for key in ("knowledge_base", "knowledge_base_name") if key in held}


def code_of(item: dict[str, Any]) -> str:
    named = hashlib.sha256(str(item["id"]).encode()).hexdigest()[:8]
    return f"{named}.{item['version']}.{item['digest'][:8]}"


def finding_code(finding: dict[str, Any]) -> str:
    return f"{hashlib.sha256(str(finding['id']).encode()).hexdigest()[:8]}.{finding['version']}"


def usable(item: dict[str, Any]) -> bool:
    return bool(item["edits"]) or item["text"] is not None


def items(talk: Talk, items: list[dict[str, Any]]) -> None:
    for item in items[:SHOWN]:
        talk.parts.append(
            {
                "type": "item",
                "item": item,
                "code": code_of(item),
                "usable": usable(item),
                **_tag(item),
            }
        )
    if len(items) > SHOWN and talk.scope.across:
        talk.text(f"{len(items) - SHOWN} more. Open their knowledge bases to see them.", "note")
    elif len(items) > SHOWN:
        talk.parts.append(
            {
                "type": "link",
                "label": f"See all {len(items)} in Watches",
                "to": "/watches?view=ready",
            }
        )


def standing(view: dict[str, Any], tasks_available: bool) -> str:
    also = " You can still ask me anything about your sources."
    if view["paused_for_everyone"]:
        return "An Admin paused work that runs by itself." + also
    if not view["available"]:
        if not tasks_available:
            return (
                "Preparing work and scheduled tasks are switched off in this install. I still "
                "answer questions and change things when you ask."
            )
        if view["mode"] == run_store.RUNNING:
            return "I run your scheduled tasks. Preparing work is switched off in this install."
    if view["mode"] == run_store.OFF:
        return "I am not started yet; an Admin can start me in Settings." + also
    if view["mode"] == run_store.COUNTING:
        return "I am only counting what I would do, and use no AI model for it yet." + also
    if view["paused"]:
        return "You paused me. Say *resume* when you want me to prepare work again."
    if view["available"] and not view["on"]:
        return "I am running, but I do not prepare work for you yet. Say *turn on* to start."
    return "I am watching what changes in the things you use."


def status(talk: Talk) -> None:
    view = talk.view()
    tasks = talk.tasks()
    talk.text(standing(view, tasks["available"]))
    running = len(view["still_running"])
    active = sum(1 for task in tasks["schedules"] if task["state"] == "active")
    week = view["week"]
    talk.facts(
        "Right now",
        [
            ("Ready for you", str(len(view["ready"]))),
            ("Running", str(running)),
            ("Active tasks", str(active)),
            ("Spent this week", f"${week['spent']:.2f} of ${week['limit']:g}"),
        ],
    )


def ready(talk: Talk) -> None:
    view = talk.view()
    if view["ready"]:
        count = len(view["ready"])
        talk.text("One thing is ready for you." if count == 1 else f"{count} things are ready.")
        items(talk, view["ready"])
        return
    talk.text("Nothing is ready for you right now.")
    if not view["on"] or view["mode"] != run_store.RUNNING:
        talk.text(standing(view, talk.context.config.agents.schedules_enabled), "note")


def _lines(talk: Talk, title: str, lines: list[dict[str, Any]]) -> None:
    shown = [
        {
            "day": line["day"],
            "label": line["label"],
            "changes": line["changes"],
            "examples": [e["title"] for e in line["examples"] if e.get("title")][:3],
            "why": " ".join(line["reasons"]),
        }
        for line in lines
    ]
    talk.parts.append({"type": "log", "title": title, "lines": shown})


def digest(talk: Talk) -> None:
    view = talk.view()
    if not (view["ready"] or view["digest"] or view["digest_lines"]):
        talk.text("Nothing new since yesterday that concerns you.")
        return
    if view["ready"]:
        count = len(view["ready"])
        talk.text(f"{count} {'thing is' if count == 1 else 'things are'} ready for you.")
        items(talk, view["ready"])
    if view["digest"]:
        talk.text("Worth knowing:")
        items(talk, view["digest"])
    if view["digest_lines"]:
        _lines(talk, "Also changed", view["digest_lines"])


def log(talk: Talk) -> None:
    quiet = talk.view()["quiet"]
    if not quiet["lines"]:
        talk.text("I left nothing out since yesterday.")
        return
    _lines(talk, "What I left out, and why", quiet["lines"])


def tasks(talk: Talk) -> None:
    held = talk.tasks()
    if not held["available"]:
        talk.text("Scheduled tasks are switched off in this install.")
        return
    if not held["schedules"]:
        talk.text("You have no scheduled tasks. Tell me what to do and when, for example:")
        example = "Every weekday at 8, tell me what changed"
        talk.parts.append({"type": "choices", "options": [{"label": example, "say": example}]})
        return
    count = len(held["schedules"])
    talk.text(f"You have {count} scheduled {'task' if count == 1 else 'tasks'}.")
    for task in held["schedules"][:SHOWN]:
        talk.parts.append({"type": "task", "task": task, **_tag(task)})
    if count > SHOWN and talk.scope.across:
        talk.text(f"{count - SHOWN} more. Open their knowledge bases to see them.", "note")
    elif count > SHOWN:
        talk.parts.append({"type": "link", "label": f"See all {count}", "to": "/schedules"})


def results(talk: Talk) -> None:
    held = talk.tasks()["schedules"]
    done = sorted(
        (task for task in held if task["last_run"]),
        key=lambda task: str(task["last_run"]["due_at"]),
        reverse=True,
    )
    if not done:
        talk.text("None of your scheduled tasks has run yet.")
        return
    for task in done[:3]:
        with kb_scope.bound(task.get("knowledge_base") or kb_scope.requested()):
            found = schedules.results(
                talk.context,
                task["id"],
                principal=talk.say.principal,
                limit=1,
                opened=not talk.say.by_agent,
            )
        for run in found["results"]:
            talk.parts.append({"type": "result", "task": task, "run": run, **_tag(task)})


def findings(talk: Talk) -> None:
    from pheasant.services import findings

    scope = talk.scope
    waiting = []
    for kb_id in agent_scope.each(scope, [scope.here] if scope.here else scope.bases):
        held = findings.list_findings(talk.context, limit=SHOWN + 1)
        waiting += [(one, held["can_review"], scope.tag(kb_id)) for one in held["findings"]]
    if not waiting:
        talk.text("No findings are waiting for a decision.")
        return
    talk.text("Other agents want to share these. Nobody else's agent sees one until you confirm.")
    for finding, can_review, tag in waiting[:SHOWN]:
        talk.parts.append(
            {
                "type": "finding",
                "finding": finding,
                "code": finding_code(finding),
                "can_review": can_review,
                **tag,
            }
        )
    if len(waiting) > SHOWN and scope.across:
        talk.text("There are more. Decide these first, then say *findings* again.", "note")
    elif len(waiting) > SHOWN:
        talk.parts.append(
            {"type": "link", "label": "See all findings", "to": "/artifacts?view=findings"}
        )


def limits(talk: Talk) -> None:
    rules = agent_settings.rules(talk.context)
    week = talk.view()["week"]
    talk.facts(
        "What I may spend",
        [
            ("Used this week", f"${week['spent']:.2f}"),
            ("One prepared item", f"${rules.item_limit:g}"),
            ("One scheduled run", f"${rules.scheduled_run_limit:g}"),
            ("You, a day", f"${rules.person_daily_limit:g}"),
            ("You, a week", f"${rules.person_weekly_limit:g}"),
            ("Everyone, a month", f"${rules.monthly_limit:g}"),
        ],
    )
    talk.text("Questions you ask yourself count toward the install's own monthly limit.", "note")


def can_do(talk: Talk) -> None:
    talk.text(CAN_DO.format(manage=MANAGE_ALL if talk.scope.wide else MANAGE_HERE))


def pause(talk: Talk) -> None:
    left = agent_settings.pause_person(talk.context, talk.who, True)["still_running"]
    after = f" {len(left)} still running will stop before its next step." if left else ""
    talk.text(f"Paused. I prepare nothing until you say *resume*.{after}")


def resume(talk: Talk) -> None:
    agent_settings.pause_person(talk.context, talk.who, False)
    talk.text("Resumed. " + standing(talk.view(), talk.context.config.agents.schedules_enabled))


def turn(on: bool) -> Callable[[Talk], None]:
    def turn(talk: Talk) -> None:
        view = prepared.turn(talk.context, on, talk.say.principal)
        if on:
            talk.text("Done. " + standing(view, talk.context.config.agents.schedules_enabled))
        else:
            talk.text("Done. I no longer prepare work for you. Your scheduled tasks still run.")

    return turn


def act(talk: Talk, heard: words.Heard) -> None:
    view = talk.view()
    held = next((i for i in view["ready"] + view["digest"] if code_of(i) == heard.code), None)
    if held is None:
        talk.text("That one changed or is gone. Say *ready* to see what is waiting.", "problem")
        return
    with kb_scope.bound(held.get("knowledge_base") or kb_scope.requested()):
        done = prepared.act(
            talk.context,
            held["id"],
            "use" if heard.intent == words.USE else "not_useful",
            held["version"],
            digest=held["digest"],
            principal=talk.say.principal,
        )
    if heard.intent == words.NOT_USEFUL:
        talk.text(f"Noted. I closed “{held['title']}” and count it as not useful.")
    elif done["state"] == "sent":
        talk.text(f"Done: {held['title']}.")
    elif done["state"] == run_store.NOT_SURE:
        talk.text("I cannot tell whether it went out, so I will not send it again.", "problem")
    else:
        talk.text(f"It did not work: {done.get('error') or 'nothing was changed'}", "problem")
