from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from pheasant.services import ServiceContext, acting
from pheasant.services.errors import InvalidRequest, PreparedItemNotFound, ScheduleNotFound

TEXT = "text"


@dataclass(frozen=True)
class Ask:
    kind: str = TEXT
    id: str = ""
    text: str = ""
    voice: str | None = None
    principal: str | None = None
    knowledge_base: str | None = None


def _artifact(context: ServiceContext, ask: Ask) -> tuple[str, str]:
    from pheasant.drafts.document import markdown_of
    from pheasant.services import artifacts

    found = artifacts.get(context, ask.id, ask.principal)
    payload = found.get("payload") or {}
    draft = payload.get("draft") or found.get("draft")
    title = str(found.get("title") or "")
    if isinstance(draft, dict):
        said = [
            f"## {section.get('title') or ''}\n\n{markdown_of(section)}"
            for section in draft.get("sections") or ()
        ]
        return title, "\n\n".join(said)
    return title, str(payload.get("answer") or payload.get("summary") or found.get("text") or "")


def _prepared(context: ServiceContext, ask: Ask) -> tuple[str, str]:
    from pheasant.persistence import prepared as store
    from pheasant.services import prepared

    who = acting.person(ask.principal)
    held = store.item(context.state, ask.id, who)
    if (
        held is None
        or held["kb_id"] != context.knowledge_base()
        or not prepared.readable(context, [held], who)
    ):
        raise PreparedItemNotFound(ask.id)
    request = held["request"]
    said = [held["title"].rstrip(".") + ".", held["summary"]]
    for edit in request.get("edits") or ():
        said += [f"Now: {edit['before']}", f"New: {edit['text']}"]
    said += [str(request.get("text") or ""), f"Why you: {held['why']}" if held["why"] else ""]
    return str(held["title"]), "\n\n".join(line for line in said if line)


def _scheduled(context: ServiceContext, ask: Ask) -> tuple[str, str]:
    from pheasant.services import schedules

    schedule_id, _, run_id = ask.id.partition("/")
    found = schedules.results(
        context, schedule_id, principal=ask.principal, limit=100, opened=False
    )
    for run in found["results"]:
        if run["id"] == run_id:
            return str(found["schedule"]["task"]), str(run["answer"] or "")
    raise ScheduleNotFound(ask.id)


READERS: dict[str, Callable[[ServiceContext, Ask], tuple[str, str]]] = {
    "artifact": _artifact,
    "prepared": _prepared,
    "scheduled": _scheduled,
}


def read(context: ServiceContext, ask: Ask) -> tuple[str, str]:
    if ask.kind == TEXT:
        most = context.config.assistant.speech.max_characters
        if not ask.text.strip():
            raise InvalidRequest("send text, or name an item to read")
        if len(ask.text) > most * 2:
            raise InvalidRequest(f"text to read aloud may hold at most {most * 2} characters")
        return "", ask.text
    reader = READERS.get(ask.kind)
    if reader is None:
        raise InvalidRequest(f"kind must be one of {', '.join((TEXT, *READERS))}")
    if not ask.id:
        raise InvalidRequest("name the item to read")
    return reader(context, ask)
