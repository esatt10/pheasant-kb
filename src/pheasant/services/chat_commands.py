from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from pheasant.services import ServiceContext, draft_chat

_FIRST = re.compile(r"\s*@([a-z][a-z0-9-]{1,30})\b[:,]?\s*(.*)", re.I | re.S)


def redirected(context: ServiceContext, request: Any) -> Any:
    from pheasant.extensions import extension_chat_commands

    found = _FIRST.match(request.question or "")
    held = extension_chat_commands().get(found.group(1).lower()) if found else None
    if held is None or held[1].redirect is None or not found.group(2).strip():
        return request
    moved = held[1].redirect(context, found.group(2).strip())
    return replace(request, **moved) if moved else request


def commander(context: ServiceContext, request: Any) -> Callable[[str, str], dict]:
    from pheasant.extensions import ChatCommandRequest, extension_chat_commands

    def run(keyword: str, text: str) -> dict[str, Any]:
        if keyword == draft_chat.KEYWORD:
            return draft_chat.run(context, request, text)
        found = extension_chat_commands().get(keyword)
        if found is None:
            raise ValueError(f"no installed extension answers @{keyword}")
        extension_id, command = found
        result = dict(
            command.run(
                context,
                ChatCommandRequest(
                    text=text,
                    keyword=keyword,
                    principal=request.principal,
                    principal_groups=tuple(request.principal_groups or ()),
                    knowledge_base=request.knowledge_base,
                    conversation_id=request.conversation_id,
                    channel=request.channel,
                    source_name=request.source_name,
                    source_names=tuple(request.source_names or ()),
                    current_document=request.current_document,
                    current_directory=request.current_directory,
                ),
            )
            or {}
        )
        return {"extension": extension_id, **result}

    return run


def remover(context: ServiceContext, request: Any) -> Callable[[list[str]], dict]:
    from pheasant.services.archive import ArchiveRequest, archive_documents

    def remove(names: list[str]) -> dict[str, Any]:
        return archive_documents(
            context,
            ArchiveRequest(
                documents=names,
                knowledge_base=request.knowledge_base,
                principal=request.principal,
                principal_groups=request.principal_groups,
                actor=request.principal or "assistant",
            ),
        )

    return remove
