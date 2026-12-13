"""Which knowledge base an MCP tool call runs in.

An HTTP request under ``/k/<kb>/`` (or with ``X-Pheasant-Knowledge-Base``) is
bound to that knowledge base for its whole length, so what it saves, lists and
reads is that one's. A tool call names its knowledge base as an argument, and
until this was bound the argument was only checked: an artifact an agent saved
"in" a pooled knowledge base landed in the configured one. Every tool is
wrapped in one place (``server._anticipated_failures``), which binds here.
"""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

from pheasant.services import kb_scope

#: Tools whose ``knowledge_base`` is the thing acted on, not where the call runs.
NAMES_ITS_SUBJECT = frozenset({"create_knowledge_base", "manage_knowledge_base"})


def bound_to(operation: str, kwargs: dict[str, Any]) -> Any:
    """A context that binds the call's ``knowledge_base``, or does nothing."""

    named = kwargs.get("knowledge_base")
    if operation in NAMES_ITS_SUBJECT or not isinstance(named, str) or not named.strip():
        return nullcontext()
    return kb_scope.bound(named)
