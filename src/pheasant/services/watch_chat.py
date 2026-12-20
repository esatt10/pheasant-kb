from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pheasant.services import ServiceContext, watches

if TYPE_CHECKING:
    from pheasant.services.assistant import AnswerRequest


def unwatcher(context: ServiceContext, request: AnswerRequest) -> Callable[[str], dict]:
    def unwatch(words: str) -> dict[str, Any]:
        return watches.unwatch_words(context, words, request.principal)

    return unwatch


def watch_keyword(context: ServiceContext, request: AnswerRequest) -> tuple[str, str | None]:
    from pheasant.assistant import keywords as first_words
    from pheasant.assistant.conversation import normalize_history

    settings = getattr(context.config, "assistant", None)
    if getattr(settings, "keywords", True) is False:
        return request.question, None
    directives = first_words.read(request.question)
    if directives.watch != "watch" or not watches.enabled(context):
        return request.question, None
    text = directives.text.strip()
    if not text:
        turns = normalize_history(request.history) or []
        previous = turns[-1].question if turns else None
        if not previous:
            return request.question, None
        return str(previous), str(previous)
    return request.question, text


def keep_watched(
    context: ServiceContext, request: AnswerRequest, question: str, payload: dict[str, Any]
) -> dict[str, Any]:
    from pheasant.services.errors import ServiceError

    if payload.get("refusal") or not str(payload.get("answer") or "").strip():
        return {"status": "not watched", "reason": "there was no answer to watch"}
    try:
        return watches.watch(
            context,
            watches.WatchRequest(
                question=question,
                principal=request.principal,
                answer=payload,
                conversation_id=request.conversation_id,
                channel=request.channel,
            ),
        )
    except ServiceError as exc:
        return {"status": "not watched", "reason": str(exc)}
