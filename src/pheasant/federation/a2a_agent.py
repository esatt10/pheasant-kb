from __future__ import annotations

import hashlib
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.a2a import protocol as p
from pheasant.federation import a2a_client, client
from pheasant.federation.client import LiveCallFailed
from pheasant.persistence import a2a_agents as store
from pheasant.persistence.a2a_store import iso

PATIENCE_SECONDS = 30.0
REUSE_SECONDS = 600.0
MAX_QUESTION = 4000
TOOL = "SendMessage"
OUTCOMES = {p.INPUT_REQUIRED: "input_required", p.AUTH_REQUIRED: "auth_required"}
_LOCKS: dict[str, threading.Lock] = {}
_GUARD = threading.Lock()


class AgentAsked(LiveCallFailed):
    def __init__(self, question: dict[str, Any]) -> None:
        super().__init__(
            f"{question['agent']} asks: {question['question']}", outcome=question["kind"]
        )
        self.question = question


def caller() -> str:
    from pheasant.security.identity import current_identity

    identity = current_identity()
    return str(identity.principal).lower() if identity is not None else "local"


def item_id(source: Any, principal: str, question: str) -> str:
    words = " ".join(str(question).lower().split())
    digest = hashlib.sha256(f"{source.name}\0{principal}\0{words}".encode()).hexdigest()
    return f"reply-{digest[:20]}"


def sendable(source: Any, question: str) -> None:
    from pheasant.security import egress

    decision = egress.check(
        question, destination=f"live:{source.name}", public=False, limit=MAX_QUESTION
    )
    if decision.held:
        kinds = ", ".join(sorted(decision.held))
        raise LiveCallFailed(f"not sent: the question holds {kinds}", outcome="held")
    if not decision.allowed:
        raise LiveCallFailed("not sent: there is no question in it", outcome="held")
    if len(question) > MAX_QUESTION:
        raise LiveCallFailed(
            f"not sent: a question is at most {MAX_QUESTION} characters", outcome="held"
        )


def _lock(name: str) -> threading.Lock:
    with _GUARD:
        return _LOCKS.setdefault(name, threading.Lock())


def headers(source: Any) -> dict[str, str]:
    from pheasant.federation import acl

    if getattr(client.settings_of(source), "auth_mode", "shared") == "delegated":
        return dict(acl.resolve_delegated_headers(source) or {})
    return client.headers_of(source)


def usable(state: Any, source: Any) -> dict[str, Any]:
    held = store.card(state, source.name)
    if held is None:
        raise LiveCallFailed("its card has not been read yet", outcome="not_connected")
    if held["status"] != store.TRUSTED:
        raise LiveCallFailed("its card is held for review", outcome="card_held")
    return held


def as_question(source: Any, row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["item_id"],
        "source": source.name,
        "agent": row["agent_name"],
        "kind": OUTCOMES[row["state"]],
        "question": row["content"],
        "asked_about": row["question"],
        "asked_at": row["replied_at"],
    }


def _recent(row: dict[str, Any] | None) -> bool:
    since = iso(datetime.now(UTC) - timedelta(seconds=REUSE_SECONDS))
    return row is not None and str(row["replied_at"]) >= since


def _content(reply: a2a_client.Reply) -> str:
    lines = [reply.text]
    if reply.citations:
        lines += ["", "Sources it cited:"]
        for cited in reply.citations:
            parts = [cited["title"], cited["where"] or cited["source"]]
            dated = f" (synced {cited['synced_at'][:10]})" if cited["synced_at"] else ""
            lines.append("- " + ", ".join(part for part in parts if part) + dated)
    return "\n".join(lines).strip()


def _kept(
    state: Any,
    kb_id: str,
    source: Any,
    card: dict[str, Any],
    question: str,
    found_id: str,
    principal: str,
    reply: a2a_client.Reply,
) -> dict[str, Any]:
    agent = str(card.get("agent_name") or source.name)
    content = _content(reply)
    if reply.state in p.INTERRUPTED and not content:
        content = (
            "It needs you to sign in before it can answer."
            if reply.state == p.AUTH_REQUIRED
            else "It needs more detail before it can answer."
        )
    row = {
        "kb_id": kb_id,
        "source_name": source.name,
        "item_id": found_id,
        "principal": principal,
        "agent_name": agent,
        "question": question,
        "state": reply.state,
        "title": f"{agent}: {question[:100]}",
        "content": content,
        "remote_task_id": reply.task_id,
        "remote_context_id": reply.context_id,
        "replied_at": iso(),
    }
    store.save_reply(state, row)
    if reply.state in p.INTERRUPTED:
        raise AgentAsked(as_question(source, row))
    if not content:
        raise LiveCallFailed("it answered with no text", outcome="empty")
    return row


def ask(
    state: Any,
    kb_id: str,
    source: Any,
    question: str,
    timeout: float,
    *,
    again: bool = False,
    principal: str | None = None,
) -> dict[str, Any]:
    who = principal or caller()
    found_id = item_id(source, who, question)
    with _lock(found_id):
        held = store.reply(state, source.name, found_id)
        if not again and _recent(held):
            if held["state"] in p.INTERRUPTED:
                raise AgentAsked(as_question(source, held))
            return held
        card = usable(state, source)
        remote = a2a_client.Remote(card["interface"], headers(source))
        reply = a2a_client.ask(remote, question, timeout)
        return _kept(state, kb_id, source, card, question, found_id, who, reply)


def proceed(
    state: Any, kb_id: str, source: Any, row: dict[str, Any], text: str, timeout: float
) -> dict[str, Any]:
    card = usable(state, source)
    remote = a2a_client.Remote(card["interface"], headers(source))
    reply = a2a_client.ask(
        remote,
        text,
        timeout,
        task_id=row["remote_task_id"],
        context_id=row["remote_context_id"],
    )
    return _kept(
        state, kb_id, source, card, row["question"], row["item_id"], row["principal"], reply
    )


def as_item(row: dict[str, Any]) -> dict[str, Any]:
    when = str(row["replied_at"])[:10]
    return {
        "id": row["item_id"],
        "title": row["title"],
        "text": f"{row['agent_name']} answered on {when}:\n\n{row['content']}",
        "text_only": True,
    }


def as_kept(row: dict[str, Any]) -> dict[str, Any]:
    when = str(row["replied_at"])
    content = (
        f"Answer from {row['agent_name']}, {when[:16].replace('T', ' ')} UTC\n\n"
        f"Asked: {row['question']}\n\n{row['content']}"
    )
    return {"item_id": row["item_id"], "title": row["title"], "url": None, "content": content}
