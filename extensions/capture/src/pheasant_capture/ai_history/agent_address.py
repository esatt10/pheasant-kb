from __future__ import annotations

import re
import secrets
from typing import Any

from pheasant.a2a import protocol as p
from pheasant.persistence import a2a_store
from pheasant.services import ServiceContext, a2a_tasks
from pheasant.services.errors import InvalidRequest
from pheasant_capture.ai_history import context as brief
from pheasant_capture.ai_history import settings, views
from pheasant_capture.ai_history.views import Filters
from pheasant_capture.service import _principal

PREFIX = "own-"
ADDRESS = re.compile(r"own-[0-9a-f]{24}")
FILTERS = tuple(Filters.__dataclass_fields__)
CONTEXT = tuple(brief.Request.__dataclass_fields__)
VIEWS = (*views.VIEWS, "context")
WHERE = "This address only reads. Rename, move, pause or forget in pheasant: AI history, at"
WRITES = re.compile(
    r"^\W*(?:please\s+|can you\s+|could you\s+)*"
    r"(rename|forget|delete|erase|remove|pause|merge|join|split|move|undo)\b",
    re.I,
)
DESCRIPTIONS = {
    "timeline": (
        "Timeline",
        "Every line and change in order, newest first.",
        ["What happened yesterday?"],
    ),
    "channels": (
        "Channels",
        "Each project, folder or chat group, with its newest line.",
        ["Which projects did I work on this week?"],
    ),
    "sessions": (
        "Sessions",
        "Each sitting with one product, with when it began and ended.",
        ["Show the last session about the parser"],
    ),
    "topics": (
        "Topics",
        "Subjects that run across conversations.",
        ["What topics are in this channel?"],
    ),
    "context": (
        "Context",
        "A brief for one channel, or the lines that match a query, inside a token budget.",
        ["Brief me on the parser project"],
    ),
}


def new_address() -> str:
    return PREFIX + secrets.token_hex(12)


def _mine(context: ServiceContext, endpoint: str) -> dict[str, Any] | None:
    if not ADDRESS.fullmatch(endpoint):
        return None
    chosen = settings.load(context.state, _principal())
    on = chosen["agent_address"] and chosen.get("source") and any(chosen["products"].values())
    return chosen if on and chosen.get("address_id") == endpoint else None


def serves(context: ServiceContext, endpoint: str) -> dict[str, Any] | None:
    chosen = _mine(context, endpoint)
    if chosen is None:
        return None
    return {
        "knowledge_base": str(chosen["knowledge_base"]),
        "name": "Your AI history",
        "description": (
            "Your own conversations with AI products, read only. Send a data part with `view` "
            "(timeline, channels, sessions, topics, context) for the rows, or ask in words."
        ),
        "skills": [
            {
                "id": name,
                "name": title,
                "description": words,
                "tags": ["ai-history", name],
                "examples": examples,
                "inputModes": ["application/json", "text/plain"],
                "outputModes": ["application/json", "text/markdown"],
            }
            for name, (title, words, examples) in DESCRIPTIONS.items()
        ],
        "version": "1.0.0",
    }


def structured(message: p.Incoming) -> dict[str, Any] | None:
    for part in message.message.get("parts") or ():
        data = part.get("data") if isinstance(part, dict) else None
        if isinstance(data, dict) and "question" not in data:
            return data
    return None


def refusal(message: p.Incoming) -> str | None:
    data = structured(message)
    if data is not None and "view" not in data:
        if data.get("action") or data.get("change"):
            return f"{WHERE} /ai-history/channels."
        return f"Name a view: {', '.join(VIEWS)}."
    if data is None and WRITES.match(message.text):
        word = WRITES.match(message.text).group(1).lower()  # type: ignore[union-attr]
        page = (
            "products" if word in ("forget", "delete", "erase", "remove", "pause") else "channels"
        )
        return f"{WHERE} /ai-history/{page}."
    return None


def read(context: ServiceContext, asked: dict[str, Any]) -> dict[str, Any]:
    view = str(asked.get("view") or "")
    if view not in VIEWS:
        raise InvalidRequest(f"view is one of {', '.join(VIEWS)}")
    if asked.get("action") or asked.get("change"):
        raise InvalidRequest(f"{WHERE} /ai-history/channels.")
    known = {"view", *(CONTEXT if view == "context" else (*FILTERS, "cursor", "limit"))}
    unknown = sorted(set(asked) - known)
    if unknown:
        raise InvalidRequest(f"{view} does not take {', '.join(unknown)}")
    given = {k: v for k, v in asked.items() if k != "view" and v is not None}
    if view == "context":
        return brief.read(context, brief.Request(**given))
    cursor, limit = given.pop("cursor", None), given.pop("limit", 50)
    return views.read(context, view, Filters(**given), cursor, limit)


def close(context: ServiceContext, chosen: dict[str, Any]) -> None:
    address = chosen.get("address_id")
    if not address:
        return
    principal = _principal()
    for row in context.state.rows(
        "SELECT task_id, state FROM a2a_tasks WHERE endpoint=? AND principal=?",
        (address, principal),
    ):
        if row["state"] in p.TERMINAL:
            continue
        a2a_tasks.stop(context, str(row["task_id"]), "This address was switched off")
    a2a_store.forget_endpoint(context.state, principal, str(address))
