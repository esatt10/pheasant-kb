from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any

from pheasant.assistant import agent_words as words
from pheasant.assistant import correction_words, request_reader, set_words
from pheasant.persistence import action_sets as set_store
from pheasant.persistence import run_store, step_lists
from pheasant.security.authorization import PermissionDenied, require_permission
from pheasant.security.authorization import told as in_words
from pheasant.services import (
    ServiceContext,
    acting,
    action_sets,
    agent_gate,
    agent_page,
    agent_scheduling,
    agent_scope,
    agent_searching,
    agent_session,
    agent_settings,
    agent_timing,
    agent_web,
    approvals,
    corrections,
    holding,
    kb_scope,
    manage_hear,
    manage_show,
    manage_talk,
    prepared,
    request_plan,
    schedules,
    session_settings,
    step_blanks,
    step_cards,
    step_runner,
    virtual_kbs,
)
from pheasant.services.errors import InvalidRequest, ReadOnlyComposition, ServiceError

SHOWN = 5
MOST_TEXT = 8_000
Part = dict[str, Any]
SUGGESTED = (
    ("What's ready?", "What's ready?"),
    ("Catch me up", "Catch me up"),
    ("My tasks", "Show my tasks"),
    ("Latest results", "Latest results"),
    ("Findings", "Findings"),
    ("What can you do?", "What can you do?"),
)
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
WIDER = "In the whole knowledge base: "
PERSON_ONLY = "Only the person can do that, in the chat or in a direct message."


@dataclass(frozen=True)
class Say:
    text: str = ""
    tz: str = "UTC"
    history: tuple[dict[str, Any], ...] = ()
    recent: tuple[dict[str, Any], ...] = ()
    previous: Mapping[str, Any] | None = None
    sources: tuple[str, ...] = ()
    channel: str = "api"
    conversation: str | None = None
    answer: bool = True
    by_agent: bool = False
    knowledge_base: str | None = None
    principal: str | None = None
    scope: str | None = None
    settings: Mapping[str, Any] | None = None
    page: Mapping[str, Any] | str | None = None
    steps: tuple[Mapping[str, Any], ...] = ()
    set: str | None = None
    values: Mapping[str, Any] = field(default_factory=dict)
    on_step: Callable[[dict[str, Any]], None] | None = None


@dataclass
class Talk:
    context: ServiceContext
    say: Say
    who: str
    scope: agent_scope.Scope
    session: str | None = None
    settings: dict[str, Any] = field(default_factory=dict)
    chosen: dict[str, Any] = field(default_factory=dict)
    parts: list[Part] = field(default_factory=list)
    page: agent_page.Page | None = None
    whole: bool = False

    @property
    def thinks(self) -> ServiceContext:
        from pheasant.services import models

        model = self.chosen.get("model")
        if model in (None, "", session_settings.AUTO):
            return self.context
        config = models.effective(self.context).config
        return replace(self.context, config=models.config_for(config, model))

    @property
    def effort(self) -> str | None:
        said = self.settings.get("reasoning")
        return said if said in ("low", "medium", "high") else None

    def web(self, text: str) -> agent_web.Web:
        return agent_web.Web(
            self.context, self.scope, text, self.say.recent, str(self.settings.get("web"))
        )

    @contextmanager
    def looking(self, name: str, values: dict[str, Any]) -> Iterator[agent_gate.Step]:
        here = self.scope.here
        with agent_gate.step(
            self.context,
            str(self.session),
            self.who,
            agent_gate.LOOK,
            name,
            kb_id=here,
            inputs=values,
        ) as step:
            step.bases = () if here or name == agent_web.LOOKUP else self.scope.bases
            yield step

    def text(self, text: str, tone: str = "plain") -> None:
        self.parts.append({"type": "text", "text": text, "tone": tone})

    def facts(self, title: str, rows: list[tuple[str, str]]) -> None:
        shown = [{"label": label, "value": value} for label, value in rows]
        self.parts.append({"type": "facts", "title": title, "rows": shown})

    def view(self) -> dict[str, Any]:
        seen = prepared.overview(self.context, self.say.principal)
        if not self.scope.across:
            return seen
        held = agent_scope.holding(self.context, self.scope, "prepared_items", self.who)
        ready, digest = [], []
        for kb_id in agent_scope.each(self.scope, held):
            one = prepared.overview(self.context, self.say.principal)
            tag = self.scope.tag(kb_id)
            ready += [{**item, **tag} for item in one["ready"]]
            digest += [{**item, **tag} for item in one["digest"]]
        return {**seen, "ready": ready, "digest": digest}

    def tasks(self) -> dict[str, Any]:
        seen = schedules.listing(self.context, self.say.principal)
        if not self.scope.across:
            return seen
        found = []
        held = agent_scope.holding(self.context, self.scope, "schedules", self.who)
        for kb_id in agent_scope.each(self.scope, held):
            listed = schedules.listing(self.context, self.say.principal)["schedules"]
            found += [{**task, **self.scope.tag(kb_id)} for task in listed]
        return {**seen, "schedules": found}


def _tag(held: dict[str, Any]) -> dict[str, str]:
    return {key: held[key] for key in ("knowledge_base", "knowledge_base_name") if key in held}


def code_of(item: dict[str, Any]) -> str:
    named = hashlib.sha256(str(item["id"]).encode()).hexdigest()[:8]
    return f"{named}.{item['version']}.{item['digest'][:8]}"


def finding_code(finding: dict[str, Any]) -> str:
    return f"{hashlib.sha256(str(finding['id']).encode()).hexdigest()[:8]}.{finding['version']}"


def usable(item: dict[str, Any]) -> bool:
    return bool(item["edits"]) or item["text"] is not None


def _items(talk: Talk, items: list[dict[str, Any]]) -> None:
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


def _status(talk: Talk) -> None:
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


def _ready(talk: Talk) -> None:
    view = talk.view()
    if view["ready"]:
        count = len(view["ready"])
        talk.text("One thing is ready for you." if count == 1 else f"{count} things are ready.")
        _items(talk, view["ready"])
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


def _digest(talk: Talk) -> None:
    view = talk.view()
    if not (view["ready"] or view["digest"] or view["digest_lines"]):
        talk.text("Nothing new since yesterday that concerns you.")
        return
    if view["ready"]:
        count = len(view["ready"])
        talk.text(f"{count} {'thing is' if count == 1 else 'things are'} ready for you.")
        _items(talk, view["ready"])
    if view["digest"]:
        talk.text("Worth knowing:")
        _items(talk, view["digest"])
    if view["digest_lines"]:
        _lines(talk, "Also changed", view["digest_lines"])


def _log(talk: Talk) -> None:
    quiet = talk.view()["quiet"]
    if not quiet["lines"]:
        talk.text("I left nothing out since yesterday.")
        return
    _lines(talk, "What I left out, and why", quiet["lines"])


def _tasks(talk: Talk) -> None:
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


def _results(talk: Talk) -> None:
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


def _findings(talk: Talk) -> None:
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


def _limits(talk: Talk) -> None:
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


def _help(talk: Talk) -> None:
    talk.text(CAN_DO.format(manage=MANAGE_ALL if talk.scope.wide else MANAGE_HERE))


def _pause(talk: Talk) -> None:
    left = agent_settings.pause_person(talk.context, talk.who, True)["still_running"]
    after = f" {len(left)} still running will stop before its next step." if left else ""
    talk.text(f"Paused. I prepare nothing until you say *resume*.{after}")


def _resume(talk: Talk) -> None:
    agent_settings.pause_person(talk.context, talk.who, False)
    talk.text("Resumed. " + standing(talk.view(), talk.context.config.agents.schedules_enabled))


def _turn(on: bool) -> Callable[[Talk], None]:
    def turn(talk: Talk) -> None:
        view = prepared.turn(talk.context, on, talk.say.principal)
        if on:
            talk.text("Done. " + standing(view, talk.context.config.agents.schedules_enabled))
        else:
            talk.text("Done. I no longer prepare work for you. Your scheduled tasks still run.")

    return turn


def _act(talk: Talk, heard: words.Heard) -> None:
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


HEARD: dict[str, Callable[[Talk], None]] = {
    words.HELP: _help,
    words.STATUS: _status,
    words.READY: _ready,
    words.CAUGHT_UP: _digest,
    words.LOG: _log,
    words.TASKS: _tasks,
    words.RESULTS: _results,
    words.FINDINGS: _findings,
    words.LIMITS: _limits,
    words.PAUSE: _pause,
    words.RESUME: _resume,
    words.ON: _turn(True),
    words.OFF: _turn(False),
}


def _opening(talk: Talk) -> None:
    view = talk.view()
    talk.text(standing(view, talk.context.config.agents.schedules_enabled))
    if soon := holding.soon_says(talk.context, None if talk.scope.wide else talk.scope.here):
        talk.text(soon)
        link = {"type": "link", "label": "Bring it back", "to": "/agent?view=approvals"}
        talk.parts.append(link)
    if view["ready"]:
        _items(talk, view["ready"])


def where(talk: Talk, text: str) -> bool:
    if not talk.scope.across:
        return True
    talk.parts += agent_scope.which(talk.scope, text)
    return False


def _near(talk: Talk, heard: manage_hear.Heard, text: str) -> None:
    several = "one of these" if len(heard.near) > 1 else "this one"
    talk.text(f"I found no knowledge base called “{heard.said}”. Did you mean {several}?")
    options = []
    for kb_id in heard.near:
        said = re.sub(re.escape(heard.said), lambda _, name=kb_id: name, text, flags=re.I)
        if said == text:
            said = f"{text} (I mean the knowledge base {kb_id})"
        options.append({"label": kb_id, "say": said})
    talk.parts.append({"type": "choices", "options": options})


def manage(talk: Talk, heard: manage_hear.Heard, text: str) -> None:
    if heard.outside:
        talk.parts += agent_scope.hand_over(talk.scope, text)
        return
    if heard.which is not None:
        talk.parts += agent_scope.which(talk.scope, text, heard.which)
        return
    if heard.near:
        _near(talk, heard, text)
        return
    if heard.problem:
        talk.text(heard.problem, "problem")
        if heard.options:
            options = [{"label": said, "say": said} for said in heard.options]
            talk.parts.append({"type": "choices", "options": options})
        return
    if heard.managed.do in manage_talk.words.READS:
        talk.parts += manage_show.show(talk.context, heard, talk.scope)
        return
    if _looks_back(talk):
        return
    say = talk.say
    with agent_timing.part(agent_timing.CARD):
        shown = manage_talk.part(
            talk.context, heard.action or {}, talk.scope, say.by_agent, talk.session
        )
    if _at_once(talk, shown):
        done = manage_talk.run(
            talk.context,
            shown["action"],
            shown["code"],
            talk.scope,
            session=talk.session,
            channel=say.channel,
            how="asked",
        )
        kept = ("says", "step", "can_undo", "open")
        told = {key: done[key] for key in kept if done.get(key)}
        talk.parts.append({"type": "done", "title": shown["title"], **told})
        talk.parts += done["parts"]
        return
    talk.parts.append({**shown, "said": text})
    if talk.say.by_agent:
        where = f": {shown['link']}" if shown.get("link") else " in the chat."
        talk.text(f"Nothing is changed until a person confirms this{where}", "note")


def _looks_back(talk: Talk) -> bool:
    day = talk.settings.get("as_of")
    if day:
        talk.text(
            f"This session looks at {day}, so I change nothing. Go back to the latest first.",
            "problem",
        )
    return bool(day)


def manage_all(talk: Talk, steps: tuple[request_reader.Step, ...], text: str, **named: Any) -> None:
    with agent_timing.part(agent_timing.NAMES):
        rows = step_cards.rows_of(talk.context, steps, talk.scope)
    if not any(one.state == step_lists.READY for one in rows):
        for step in steps[:1]:
            heard = manage_hear.settle(talk.context, words_of(step), talk.scope)
            if heard is not None and (heard.which or heard.near or heard.problem):
                manage(talk, heard, text)
                return
        talk.text(str(rows[0].shown["problem"]), "problem")
        return
    if all(step.do in manage_talk.words.READS for step in steps):
        for step in steps:
            heard = manage_hear.settle(talk.context, words_of(step), talk.scope)
            if heard is not None:
                talk.parts += manage_show.show(talk.context, heard, talk.scope)
        return
    if _looks_back(talk):
        return
    say = talk.say
    kept = talk.page.kept() if talk.page is not None else None
    session, by_agent = str(talk.session), say.by_agent
    with agent_timing.part(agent_timing.CARD):
        shown = step_cards.prepare(
            talk.context,
            steps,
            talk.scope,
            session,
            by_agent=by_agent,
            page=kept,
            rows=rows,
            **named,
        )
    list_id = shown["list"]
    quiet = talk.settings.get("without_asking") == "changes" and not say.by_agent
    if quiet and step_runner.press_quietly(talk.context, list_id, "asked", say.channel):
        shown = step_cards.part(talk.context, list_id)
        if shown["list_state"] == step_lists.DONE:
            talk.parts += [
                {"type": "done", "title": one["title"], "says": one["says"], "step": one["step"]}
                | ({"can_undo": True} if one["can_undo"] else {})
                for one in shown["steps"]
            ]
            return
    talk.parts.append({**shown, "said": text})
    if say.by_agent:
        where = f": {shown['link']}" if shown.get("link") else " in the chat."
        talk.text(f"Nothing is changed until a person confirms this{where}", "note")


def words_of(step: request_reader.Step) -> manage_talk.words.Managed:
    return manage_talk.words.Managed(step.do, True, dict(step.values))


def _at_once(talk: Talk, shown: Part) -> bool:
    if talk.say.by_agent or shown["danger"] or shown["warnings"] or not shown["code"]:
        return False
    if shown["action"].get("from_web") or shown["level"] > 3:
        return False
    return talk.settings.get("without_asking") == "changes"


def _corrects_in(talk: Talk, pages: tuple[dict[str, Any], ...]) -> list[str]:
    configured = talk.context.config.knowledge_base_id
    owners = {
        kb_scope.owner_of(str(page.get("source") or page.get("source_id") or ""), configured)
        for page in pages
    }
    return [kb_id for kb_id in talk.scope.bases if kb_id in owners]


def _correction(talk: Talk, heard: correction_words.Heard, text: str) -> bool:
    before = talk.say.previous or {}
    pages = tuple(page for page in before.get("documents") or () if isinstance(page, dict))
    here = talk.scope.here
    if talk.scope.across:
        held = _corrects_in(talk, pages)
        if len(held) != 1:
            if heard.needs_field:
                return False
            talk.parts += agent_scope.which(talk.scope, text, held)
            return True
        here = held[0]
    asked = corrections.Asked(
        said=heard.correct,
        question=before.get("question"),
        answer=before.get("answer"),
        answer_id=before.get("answer_id"),
        documents=pages,
        knowledge_base=here,
    )
    draft = corrections.draft(talk.context, asked)
    if heard.needs_field and not draft["suggested"]:
        return False
    talk.parts.append({**draft, **talk.scope.tag(here)})
    return True


def _question(talk: Talk, text: str) -> None:
    from pheasant.services.assistant import AnswerRequest, answer

    say, scope = talk.say, talk.scope
    given = session_settings.request_values(talk.chosen)
    asked, narrow = text, _narrow(talk, given)
    if not talk.whole:
        text = agent_page.about(talk.page, text)
    if not say.answer:
        shown = {"question": text, "session": talk.session, **({"with": given} if given else {})}
        if narrow is not None:
            shown |= {"looked_in": list(narrow.names), "wider": f"{WIDER}{asked}"}
        talk.parts.append({"type": "question", **shown, **scope.tag(scope.here)})
        return
    if narrow is not None:
        talk.text(f"I looked only in {agent_page.listed(narrow.names)}.", "note")
    given.pop("knowledge_bases", None)
    sources = given.pop("source_names", None)
    with agent_timing.part(agent_timing.ANSWER):
        found = answer(
            talk.context,
            AnswerRequest(
                question=text,
                source_names=list(say.sources) or sources,
                principal=say.principal,
                conversation_id=talk.session,
                channel=say.channel,
                history=list(say.history),
                knowledge_bases=list(scope.bases) if scope.across else None,
                **given,
            ),
        )
    talk.parts.append({"type": "answer", "answer": found, **scope.tag(scope.here)})
    if narrow is not None:
        wider = {"label": "Ask the whole knowledge base", "say": f"{WIDER}{asked}"}
        talk.parts.append({"type": "choices", "options": [wider]})


def _narrow(talk: Talk, given: dict[str, Any]) -> agent_page.Narrow | None:
    chosen = given.get("source_names") or given.get("knowledge_bases") or given.get("path_prefix")
    if talk.whole or chosen or talk.say.sources:
        return None
    narrow = agent_page.narrow(talk.page)
    if narrow is not None:
        given["source_names"] = list(narrow.sources)
        if narrow.folder:
            given["path_prefix"] = narrow.folder
    return narrow


def reply(context: ServiceContext, say: Say, strict: bool = False) -> dict[str, Any]:
    require_permission("knowledge.use")
    text, to_agent = request_reader.said_to_agent(str(say.text or "").strip()[:MOST_TEXT])
    page = agent_page.given(say.page)
    text, whole = agent_page.whole(text)
    base = say.knowledge_base or (page.knowledge_base if page else None)
    kind = say.scope or (agent_scope.WORKSPACE if page else None)
    scope = agent_scope.resolve(context, kind, base, say.sources)
    outside = False
    given = bool(say.steps or say.set)
    if not given and (named := agent_scope.said_where(text)) is not None:
        found = manage_hear.find_base(context, named[0], scope)
        mine = found is not None and scope.wide and virtual_kbs.find(context, found)
        if found is not None and (found in scope.names or mine):
            page = page if found == scope.here else None
            scope, text = scope.at(found), named[1]
        elif found is not None and not scope.wide:
            outside = True
    from pheasant.services.agent_talk_text import as_text

    talk = Talk(context, say, acting.person(say.principal), scope, whole=whole)
    if text or given:
        text = text or ("Do these steps" if say.steps else f"Run {say.set}")
        agent_searching.open_session(talk)
        scope = talk.scope
    talk.page = agent_page.read(context, page, scope)
    here, session = kb_scope.bound(scope.here), agent_session.bound(talk.session)
    with here, session, agent_timing.clock() as took, agent_searching.recorded(talk, text) as step:
        if outside:
            talk.parts += agent_scope.hand_over(scope, text)
            intent = "manage"
        else:
            intent = _reply(talk, text, to_agent, strict)
        if step is not None:
            step.replied = as_text(talk.parts)
            step.result = {
                "intent": intent,
                "shown": [part["type"] for part in talk.parts],
                "took": took.told(),
            }

    return {
        "scope": scope.kind,
        "knowledge_base": scope.here,
        "intent": intent,
        "session": talk.session,
        "parts": talk.parts,
        "text": as_text(talk.parts),
        "suggestions": [{"label": label, "say": said} for label, said in SUGGESTED],
        **({"page": _looks(talk)} if talk.page is not None and intent == "opening" else {}),
        **({"early": True} if _early_on(context) else {}),
    }


def _looks(talk: Talk) -> dict[str, Any]:
    assert talk.page is not None
    told = agent_page.looks(talk.page)
    sets = action_sets.offered(talk.context, talk.page)
    return {**told, "offers": [*sets, *told["offers"]][: agent_page.MOST_OFFERS]}


UNREAD = (
    "That sounds like something for me to do, but the AI model did not read it. Nothing is "
    "changed. Say it in other words, or one thing at a time."
)


def _reply(talk: Talk, text: str, to_agent: bool, strict: bool = False) -> str:
    if not text:
        if talk.page is None:
            _opening(talk)
        return "opening"
    try:
        if talk.say.set:
            return _set(talk, action_sets.find(talk.context, talk.say.set), talk.say.values, text)
        if talk.say.steps:
            return _steps(talk, text)
        heard = words.read(text)
        if heard is not None:
            return _standing_order(talk, heard)
        if (kept := _about_sets(talk, text)) is not None:
            return kept
        return _request(talk, text, to_agent)
    except (ServiceError, PermissionDenied) as exc:
        if strict:
            raise
        if not isinstance(exc, ReadOnlyComposition):
            talk.text(in_words(exc), "problem")
        elif talk.scope.wide:
            talk.text(str(exc), "problem")
        else:
            talk.parts += agent_scope.hand_over(talk.scope, text)
        return "manage"


def _about_sets(talk: Talk, text: str) -> str | None:
    if set_words.shows(text):
        held = action_sets.listing(talk.context)
        talk.text(f"You can run {len(held['sets'])} sets of steps by name.")
        talk.parts.append({"type": "sets", "sets": held["sets"]})
        return "sets"
    if (name := set_words.saved_as(text)) is not None:
        last = step_lists.latest(
            talk.context.state, str(talk.session), approvals._names(talk.context)
        )
        if last is None and " set " not in f" {text.lower()} ":
            return None
        step = request_reader.Step("sets.save", {"name": name, "list": "last"})
        manage(talk, _heard(talk, step), text)
        return "manage"
    if (found := action_sets.heard(talk.context, text)) is not None:
        return _set(talk, *found, text)
    return None


def _heard(talk: Talk, step: request_reader.Step) -> manage_hear.Heard:
    heard = manage_hear.settle(talk.context, words_of(step), talk.scope)
    if heard is None:
        raise InvalidRequest("I could not tell what to change. Name it and say it again.")
    return heard


def _set(talk: Talk, held: Mapping[str, Any], values: Mapping[str, Any], text: str) -> str:
    if talk.scope.across:
        if not held["shared_kb"] or held["shared_kb"] not in talk.scope.names:
            talk.parts += agent_scope.which(talk.scope, text)
            return "manage"
        talk.scope = talk.scope.at(held["shared_kb"])
    with kb_scope.bound(talk.scope.here):
        steps = action_sets.filled(talk.context, held, talk.scope, talk.page, values)
        manage_all(
            talk,
            steps,
            text,
            named=held["name"],
            set_id=held["id"],
            set_version=int(held["version"]),
        )
    if held["owner"] is not None:
        set_store.ran(talk.context.state, held["id"])
    return "manage"


def run_set(context: ServiceContext, say: Say) -> dict[str, Any]:
    require_permission("knowledge.use")
    held = action_sets.find(context, str(say.set))
    named = replace(say, set=held["id"], text=f"Run {held['name']}")
    found = reply(context, named, strict=True)
    card = next((one for one in found["parts"] if one.get("list")), None)
    if card is None:
        done = [one for one in found["parts"] if one["type"] == "done"]
        return {**found, "set": held["id"], "list": None, "state": "done" if done else "unclear"}
    return {
        **found,
        "set": held["id"],
        "list": card["list"],
        "state": card["list_state"],
        "approval": card.get("approval"),
        "link": card.get("link"),
        "steps": card["steps"],
    }


def _steps(talk: Talk, text: str) -> str:
    said = step_blanks.known_steps(list(talk.say.steps))
    steps = agent_page.fill(talk.context, talk.page, said)
    try:
        manage_all(talk, steps, text)
    except agent_scope.OutsideKnowledgeBase:
        talk.parts += agent_scope.hand_over(talk.scope, text)
    return "manage"


def _standing_order(talk: Talk, heard: words.Heard) -> str:
    if talk.say.by_agent and heard.intent in words.CHANGES:
        talk.text(PERSON_ONLY, "problem")
        return heard.intent
    try:
        if heard.code:
            _act(talk, heard)
        else:
            HEARD[heard.intent](talk)
    except ReadOnlyComposition:
        raise
    except ServiceError as exc:
        talk.text(str(exc), "problem")
    return heard.intent


def _request(talk: Talk, text: str, to_agent: bool) -> str:
    fixed = correction_words.read(text, bool((talk.say.previous or {}).get("answer")))
    if fixed is not None and fixed.sure and _correction(talk, fixed, text):
        return "correction"
    later = talk.context.config.agents.schedules_enabled and schedules.asks(text)
    searches = not later and agent_web.asks(text)
    if searches:
        return _seen(talk, agent_searching.search(talk, text), text)
    if later and agent_scheduling.own_times(talk, text):
        return "manage"
    if not later and request_reader.simple(text) and _by_words(talk, text):
        return "manage"
    if not later:
        if not to_agent and _listed(talk, text):
            _question(talk, text)
            return "question"
        asked = request_plan.Asked(
            text,
            talk.say.recent,
            talk.scope,
            to_agent,
            talk.effort,
            talk.web(text).offered,
            talk.page,
            _early(talk),
        )
        plan = request_plan.read(talk.thinks, asked)
        unread = plan is None or plan.kind == request_reader.UNREAD
        if unread and _by_words(talk, text):
            return "manage"
        if unread and fixed is not None and _correction(talk, fixed, text):
            return "correction"
        if plan is not None and plan.kind != request_reader.QUESTION:
            return _planned(talk, plan, text)
        _question(talk, text)
        return "question"
    agent_scheduling.schedule(talk, agent_page.spelled(talk.page, text))
    return "schedule"


def _early_on(context: ServiceContext) -> bool:
    return bool(agent_settings.rules(context).first_step_early)


def _early(talk: Talk) -> Callable[[int, request_reader.Step], None] | None:
    told = talk.say.on_step
    if told is None or not _early_on(talk.context):
        return None
    return lambda n, step: told({"n": n, "do": step.do, "says": action_sets.step_says(step)})


def _listed(talk: Talk, text: str) -> bool:
    from pheasant.assistant import inventory

    names = [
        name for kb_id in talk.scope.bases for name in manage_hear._sources(talk.context, kb_id)
    ]
    mode = talk.context.config.assistant.inventory.mode
    return inventory.read_question(text, mode=mode, sources=names) is not None


def _look(talk: Talk, plan: request_reader.Plan, text: str) -> str:
    return _seen(talk, agent_searching.look(talk, plan.looks, text), text)


def _seen(talk: Talk, found: request_reader.Plan | None, text: str) -> str:
    return _planned(talk, found, text) if found is not None else "look"


def _by_words(talk: Talk, text: str) -> bool:
    if (pointed := _pointed(talk, text)) is not None:
        manage_all(talk, pointed, text)
        return True
    said = manage_talk.words.read(text)
    if said is not None and agent_page.unsettled(talk.page, said.values):
        return False
    managed = manage_hear.hear(talk.context, text, talk.scope)
    if managed is None:
        return False
    manage(talk, managed, text)
    return True


def _pointed(talk: Talk, text: str) -> tuple[request_reader.Step, ...] | None:
    if talk.page is None or not talk.page.chosen or not agent_page.points(text):
        return None
    said = manage_talk.words.read(text)
    if said is None or said.do in manage_talk.words.READS:
        return None
    before = (request_reader.Step(said.do, dict(said.values)),)
    steps = agent_page.settle(talk.page, before, text)
    return steps if steps != before else None


def _planned(talk: Talk, plan: request_reader.Plan, text: str) -> str:
    if plan.kind == request_reader.UNREAD:
        talk.text(UNREAD, "problem")
        return "ask"
    if plan.kind == request_reader.LOOK:
        return _look(talk, plan, text)
    if plan.kind == request_reader.ASK:
        talk.text(plan.text)
        if plan.options:
            options = [{"label": said, "say": said} for said in plan.options]
            talk.parts.append({"type": "choices", "options": options})
        return "ask"
    if plan.kind == request_reader.SCHEDULE:
        if not talk.context.config.agents.schedules_enabled:
            talk.text(
                "Scheduled tasks are switched off in this install. An Admin can switch them on."
            )
            return "schedule"
        agent_scheduling.schedule(talk, agent_page.spelled(talk.page, text))
        return "schedule"
    if plan.kind == request_reader.CORRECT:
        _correction(talk, correction_words.Heard(plan.text), text)
        return "correction"
    steps = agent_page.settle(talk.page, plan.steps, text)
    if len(steps) > 1:
        try:
            manage_all(talk, steps, text)
        except agent_scope.OutsideKnowledgeBase:
            talk.parts += agent_scope.hand_over(talk.scope, text)
        return "manage"
    first = manage_hear.settle(talk.context, words_of(steps[0]), talk.scope)
    if first is None:
        raise InvalidRequest("I could not tell what to change. Name it and say it again.")
    manage(talk, first, text)
    return "manage"
