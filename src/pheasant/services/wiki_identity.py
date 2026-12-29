from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from pheasant.security import workers
from pheasant.security.authorization import PermissionDenied, require_permission
from pheasant.services import ServiceContext, kb_scope

NAME = "Wiki writer"
OWNER = "wiki-writer"
WRITER = workers.declare(
    OWNER, "Reads one knowledge base and writes the wiki pages of that same one", ("knowledge.use",)
).name
_FOR: ContextVar[str | None] = ContextVar("pheasant_wiki_for", default=None)


@contextmanager
def writing_for(context: ServiceContext, kb_id: str) -> Iterator[None]:
    token = _FOR.set(kb_id)
    try:
        with workers.act_as(WRITER), kb_scope.bound_owner(context.state, kb_id):
            yield
    finally:
        _FOR.reset(token)


def is_writer() -> bool:
    acting = workers.acting()
    return acting is not None and acting.name == WRITER


def require_writer(context: ServiceContext) -> None:
    if is_writer():
        if _FOR.get() != context.knowledge_base():
            raise PermissionDenied("the wiki writer works in one knowledge base at a time")
        return
    require_permission("artifacts.manage")


def described(record: dict[str, Any]) -> str:
    return NAME if record.get("owner") == OWNER else str(record.get("owner") or "")
