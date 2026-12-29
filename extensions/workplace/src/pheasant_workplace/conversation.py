from __future__ import annotations

import contextlib
import logging
import re
import urllib.parse
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Protocol

from pheasant.security.identity import WORKPLACE_LINK, Identity, bind_identity, reset_identity
from pheasant.services.agent_talk_text import drawing_text
from pheasant_workplace import cards, findings, store

logger = logging.getLogger(__name__)

HISTORY_TURNS = 6
MAX_SOURCES = 8
HELP = (
    "Ask me a question about what this channel's knowledge base holds, and I'll answer "
    "with the sources I used.\n"
    "- *save*: keep this thread in the knowledge base\n"
    "- *watch <question>*: tell me when its answer changes\n"
    "- *findings*: what agents want to share, for you to confirm or reject\n"
    "- *help*: this message\n\n"
    "In a direct message I also show what the agent has for you: *ready*, *digest*, *tasks*, "
    "*results*, *status*, *limits*, *pause* and *resume*."
)
_PRESS = re.compile(rf"({cards.APPROVE}|{cards.DECLINE}) (ap-[0-9a-f]{{32}})", re.IGNORECASE)
ONLY_YOU = "That is about you, so ask me in a direct message."


class Outlet(Protocol):
    platform: str

    def post(self, text: str, parts: list[dict[str, Any]] | None = None, base: str = "") -> str: ...

    def update(self, handle: str, text: str) -> None: ...

    def private(self, text: str) -> None: ...


@dataclass(frozen=True)
class Incoming:
    platform: str
    team: str
    channel: str
    user: str
    text: str
    thread: str
    direct: bool = False
    user_name: str = ""

    @property
    def thread_key(self) -> str:
        return f"{self.channel}:{self.thread}"


def public_url(services: Any, identity_service: Any = None) -> str:
    import os

    configured = str(store.settings(services).get("public_url") or "").rstrip("/")
    if configured:
        return configured
    if identity_service is not None:
        found = identity_service.public_url(os.environ.get("PHEASANT_PUBLIC_URL", ""))
        if found:
            return found
    return os.environ.get("PHEASANT_PUBLIC_URL", "").rstrip("/")


def link_identity(link: store.Link) -> Identity:
    data = link.identity
    permissions = data.get("permissions")
    return Identity(
        principal=link.principal,
        method=str(data.get("method") or WORKPLACE_LINK),
        display_name=str(data.get("display_name") or link.principal),
        subject=str(data.get("subject") or ""),
        roles=tuple(data.get("roles") or ()),
        tenant_id=str(data.get("tenant_id") or ""),
        permissions=tuple(permissions) if permissions is not None else None,
        client_name=f"{link.platform} link",
    )


@contextlib.contextmanager
def acting_as(identity: Identity, identity_service: Any = None) -> Iterator[None]:
    from pheasant.security.authorization import _REFRESH

    token = bind_identity(identity)
    refresh = None
    if identity_service is not None and getattr(identity_service, "enforcing", False):
        refresh = _REFRESH.set(lambda current: identity_service.refresh_identity(current))
    try:
        yield
    finally:
        if refresh is not None:
            _REFRESH.reset(refresh)
        reset_identity(token)


def current_access(identity: Identity, identity_service: Any = None) -> Identity | None:
    if identity_service is None or not getattr(identity_service, "enforcing", False):
        return identity
    return identity_service.refresh_identity(identity)


def handle(services: Any, incoming: Incoming, outlet: Outlet, identity_service: Any = None) -> None:
    try:
        _handle(services, incoming, outlet, identity_service)
    except Exception as exc:  # noqa: BLE001 - the person is told; the log has the rest
        logger.warning("workplace %s message failed", incoming.platform, exc_info=True)
        with contextlib.suppress(Exception):
            outlet.post(f"Sorry, I couldn't answer that: {_reason(exc)}")


def _reason(exc: Exception) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text[:300]


def _handle(services: Any, incoming: Incoming, outlet: Outlet, identity_service: Any) -> None:
    settings = store.settings(services)
    binding = None
    if incoming.direct:
        if not settings.get("direct_messages", True):
            outlet.post(
                "Direct messages to pheasant are turned off here. Ask in a connected channel."
            )
            return
    else:
        binding = store.binding(services, incoming.platform, incoming.channel)
        if binding is None and settings.get("unbound_channels") != "allow":
            outlet.post(
                "This channel isn't connected to a knowledge base yet. An admin can connect "
                "it on pheasant's Workplace page."
            )
            return
    link = store.link(services, incoming.platform, incoming.team, incoming.user)
    if link is None:
        _offer_link(services, incoming, outlet, identity_service)
        return
    identity = current_access(link_identity(link), identity_service)
    if identity is None:
        outlet.post("Your pheasant access has been removed, so I can't answer for you here.")
        return
    with acting_as(identity, identity_service):
        from pheasant.services.region_controls import suspension

        refusal = suspension(services.config)
        if refusal is not None:
            outlet.post(f"pheasant is paused for now: {refusal}")
            return
        command, _, rest = incoming.text.strip().partition(" ")
        word = command.lower().lstrip("/")
        if not incoming.text.strip() or word == "help":
            outlet.post(HELP)
        elif word == "save" and not rest.strip():
            _save(services, incoming, outlet, binding, settings, identity)
        elif word == "watch" and rest.strip():
            _watch(services, incoming, outlet, binding, rest.strip(), identity)
        elif word == "findings" and not rest.strip():
            base = public_url(services, identity_service)
            findings.show(services, outlet, *scope(services, binding), base, incoming.direct)
        elif (decision := findings.decision(word, rest)) is not None:
            findings.decide(services, outlet, *scope(services, binding), *decision, incoming.direct)
        elif (press := _PRESS.fullmatch(incoming.text.strip())) is not None:
            if incoming.direct:
                _press(services, incoming, outlet, press, public_url(services, identity_service))
            else:
                outlet.post(ONLY_YOU)
        elif _for_agent(services, incoming):
            if incoming.direct:
                _agent(services, incoming, outlet, identity, identity_service)
            else:
                outlet.post(ONLY_YOU)
        elif not (
            incoming.direct and _does_work(services, incoming, outlet, identity, identity_service)
        ):
            _answer(services, incoming, outlet, binding, identity)


def _press(services: Any, incoming: Incoming, outlet: Outlet, press: Any, base: str) -> None:
    from pheasant.services import approvals

    yes = press[1].lower() == cards.APPROVE
    done = approvals.decide(services, press[2], yes, channel=incoming.platform)
    outlet.post(
        done["says"], [{"type": "text", "text": done["says"]}, *done.get("parts", [])], base
    )


def _for_agent(services: Any, incoming: Incoming) -> bool:
    from pheasant.assistant import agent_words, manage_words
    from pheasant.services import schedules

    if agent_words.read(incoming.text) is not None or manage_words.read(incoming.text) is not None:
        return True
    later = services.config.agents.schedules_enabled and schedules.asks(incoming.text)
    return incoming.direct and later


def _agent(
    services: Any, incoming: Incoming, outlet: Outlet, identity: Identity, identity_service: Any
) -> None:
    from pheasant.assistant import agent_words, manage_words
    from pheasant.services import agent_talk

    base = public_url(services, identity_service)
    if agent_words.read(incoming.text) is None and manage_words.read(incoming.text) is None:
        text = "I can do that on a schedule. Check it in pheasant before it starts."
        to = f"/agent?say={urllib.parse.quote(incoming.text[:1500])}"
        link = {"type": "link", "label": "Check the task", "to": to}
        outlet.post(text, [{"type": "text", "text": text}, link], base)
        return
    said = agent_talk.reply(
        services,
        agent_talk.Say(incoming.text, channel=incoming.platform, principal=identity.principal),
    )
    outlet.post(said["text"], said["parts"], base)


def _does_work(
    services: Any, incoming: Incoming, outlet: Outlet, identity: Identity, identity_service: Any
) -> bool:
    from pheasant.services import agent_talk

    turns = store.turns(services, incoming.platform, incoming.thread_key, HISTORY_TURNS)
    last = turns[-1] if turns else None
    said = agent_talk.reply(
        services,
        agent_talk.Say(
            incoming.text,
            channel=incoming.platform,
            answer=False,
            principal=identity.principal,
            recent=tuple({"said": turn["question"], "replied": turn["answer"]} for turn in turns),
            previous={"question": last["question"], "answer": last["answer"]} if last else None,
        ),
    )
    if said["intent"] == "question":
        return False
    parts = [
        {**part, "said": incoming.text} if part["type"] == "correction" else part
        for part in said["parts"]
    ]
    outlet.post(said["text"], parts, public_url(services, identity_service))
    return True


def _offer_link(services: Any, incoming: Incoming, outlet: Outlet, identity_service: Any) -> None:
    private_here = incoming.direct or getattr(outlet, "private_anywhere", False)
    if not private_here:
        outlet.post(
            "I don't know who you are in pheasant yet. Send me a direct message and I'll "
            "give you a link to connect your account."
        )
        return
    code = store.new_code(
        services,
        incoming.platform,
        incoming.team,
        incoming.user,
        incoming.user_name or incoming.user,
    )
    base = public_url(services, identity_service)
    where = (
        f"{base}/workplace?code={code}" if base else f"pheasant's Workplace page with code {code}"
    )
    outlet.private(
        "To answer you here I need to know who you are in pheasant. Open "
        f"{where} and confirm. The code works once, for the next 10 minutes."
    )


def scope(services: Any, binding: store.Binding | None) -> tuple[str | None, list[str] | None]:
    if binding is None:
        return None, None
    return binding.knowledge_base or None, list(binding.sources) or None


def _in_scope(citation: dict[str, Any], sources: list[str] | None) -> bool:
    if not sources or citation.get("type") == "web_page" or citation.get("origin") == "web":
        return True
    name = str(citation.get("source_id") or citation.get("source") or "")
    return any(name == source or name.endswith(f"~{source}") for source in sources)


def _source_line(citation: dict[str, Any]) -> str:
    title = str(
        citation.get("title") or citation.get("relative_path") or citation.get("url") or "source"
    )
    where = citation.get("source_id") or citation.get("source") or ""
    url = citation.get("url")
    label = f"[{title}]({url})" if url else title
    return f"[{citation.get('index', '?')}] {label}" + (f" ({where})" if where and not url else "")


def format_answer(result: dict[str, Any], sources: list[str] | None) -> str:
    text = str(result.get("answer") or "").strip() or "I couldn't find that in the knowledge base."
    citations = [c for c in result.get("citations") or [] if isinstance(c, dict)]
    kept = [c for c in citations if _in_scope(c, sources)]
    if len(kept) < len(citations):
        dropped = {str(c.get("index")) for c in citations if c not in kept}
        text = re.sub(
            r"\[(\d+)\]", lambda m: "" if m.group(1) in dropped else m.group(0), text
        ).strip()
    if drawn := drawing_text(result.get("visual")):
        text += f"\n\n{drawn}"
    lines = [_source_line(c) for c in kept[:MAX_SOURCES]]
    if len(kept) > MAX_SOURCES:
        lines.append(f"and {len(kept) - MAX_SOURCES} more")
    conflicts = result.get("conflicts") or {}
    if isinstance(conflicts, dict) and conflicts.get("pairs"):
        text += "\n\nSome of these sources disagree; the web app shows both sides."
    return text + ("\n\n*Sources*\n" + "\n".join(lines) if lines else "")


def _answer(
    services: Any,
    incoming: Incoming,
    outlet: Outlet,
    binding: store.Binding | None,
    identity: Identity,
) -> None:
    from pheasant.services.assistant import AnswerRequest, answer

    knowledge_base, sources = scope(services, binding)
    handle = outlet.post("Looking that up…")
    history = [
        {"question": turn["question"], "answer": turn["answer"]}
        for turn in store.turns(services, incoming.platform, incoming.thread_key, HISTORY_TURNS)
    ]
    result = answer(
        services,
        AnswerRequest(
            question=incoming.text,
            knowledge_base=knowledge_base,
            source_names=sources,
            principal=identity.principal,
            conversation_id=f"{incoming.platform}:{incoming.thread_key}",
            channel=incoming.platform,
            history=history,
        ),
    )
    text = format_answer(result, sources)
    outlet.update(handle, text)
    store.add_turn(
        services,
        incoming.platform,
        incoming.thread_key,
        identity.principal,
        incoming.text,
        str(result.get("answer") or ""),
    )


def thread_document(incoming: Incoming, messages: list[dict[str, str]], note: str = "") -> str:
    lines = [f"# {incoming.platform.title()} thread {incoming.thread}", ""]
    lines.append(f"Channel: {incoming.channel}")
    if note:
        lines += ["", note]
    lines.append("")
    for message in messages:
        speaker = message.get("user") or "someone"
        lines += [f"**{speaker}**", "", message.get("text", "").strip(), ""]
    return "\n".join(lines).rstrip() + "\n"


def _save(
    services: Any,
    incoming: Incoming,
    outlet: Outlet,
    binding: store.Binding | None,
    settings: dict[str, Any],
    identity: Identity,
) -> None:
    from pheasant.security.authorization import allowed
    from pheasant.services.ingestion import SubmissionItem, SubmissionRequest, submit

    if not allowed("sources.manage"):
        outlet.post("Saving a thread adds to the knowledge base, which needs Contributor access.")
        return
    note = ""
    reader = getattr(outlet, "thread", None)
    if callable(reader):
        messages = [m for m in reader() if m.get("text") and m["text"].lower() != "save"]
    else:
        messages = []
        for turn in store.turns(services, incoming.platform, incoming.thread_key, 200):
            messages += [
                {"user": turn["principal"], "text": turn["question"]},
                {"user": "pheasant", "text": turn["answer"]},
            ]
        note = "Only the questions asked of pheasant and its answers are kept."
    if not messages:
        outlet.post("There's nothing in this thread to save yet.")
        return
    source = (binding.save_source if binding else None) or settings.get("save_source")
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", f"{incoming.channel}-{incoming.thread}").strip("-")
    content = thread_document(incoming, messages, note).encode("utf-8")
    result = submit(
        services,
        SubmissionRequest(
            items=[
                SubmissionItem(
                    relative_path=f"{incoming.platform}/{safe}.md",
                    content=content,
                    metadata={"platform": incoming.platform, "channel": incoming.channel},
                )
            ],
            source_name=str(source),
            knowledge_base=binding.knowledge_base if binding else None,
            agent_id=f"workplace:{incoming.platform}",
        ),
    )
    if not result.get("accepted"):
        outlet.post("I couldn't save this thread; the knowledge base refused the document.")
        return
    from pheasant.services.attachments import archive_start
    from pheasant.services.ingestion import register_landing_source

    register_landing_source(
        services.config, services.state, result["source_name"], result["directory"]
    )
    try:
        archive_start(services, result["source_name"])
    except Exception:  # noqa: BLE001 - saved either way; the next sync indexes it
        logger.warning("could not start a sync of %s", result["source_name"], exc_info=True)
    suffix = " Only pheasant's questions and answers were kept." if note else ""
    outlet.post(
        f"Saved {len(messages)} messages to *{source}*. They'll be searchable once indexed.{suffix}"
    )


def _watch(
    services: Any,
    incoming: Incoming,
    outlet: Outlet,
    binding: store.Binding | None,
    question: str,
    identity: Identity,
) -> None:
    from pheasant.services.watches import WatchRequest, watch

    _knowledge_base, sources = scope(services, binding)
    result = watch(
        services,
        WatchRequest(
            question=question,
            principal=identity.principal,
            sources=sources or [],
            conversation_id=f"{incoming.platform}:{incoming.thread_key}",
            channel=incoming.platform,
        ),
    )
    title = result.get("title") or question
    outlet.post(
        f"Watching “{title}”. I'll message you when its answer changes "
        "(change where notices go on pheasant's Workplace page)."
    )
