from __future__ import annotations

from contextlib import nullcontext
from typing import Any

from pheasant.services import kb_scope

NAMES_ITS_SUBJECT = frozenset({"create_knowledge_base", "manage_knowledge_base"})


def bound_to(operation: str, kwargs: dict[str, Any]) -> Any:
    named = kwargs.get("knowledge_base")
    if operation in NAMES_ITS_SUBJECT or not isinstance(named, str) or not named.strip():
        return nullcontext()
    return kb_scope.bound(named)
