"""Refusals of the pooled knowledge bases (``services/knowledge_bases.py``).

Their own module because ``services/errors.py`` sits at its size budget. That
module re-exports them at its end, so the readiness contract's refusal-code
table, derived from it, still lists every one. Import them from
``pheasant.services.errors``, never from here: this module imports that one.
"""

from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = [
    "CompositionChanged",
    "CompositionUnsupported",
    "ConfiguredKnowledgeBase",
    "DependentsAcknowledgementRequired",
    "ReadOnlyComposition",
    "ScopeLimitExceeded",
    "TaskExpired",
    "KnowledgeBaseArchived",
    "KnowledgeBaseExists",
    "KnowledgeBaseLimit",
    "KnowledgeBaseNotServedHere",
    "KnowledgeBaseRequired",
    "KnowledgeBaseScopeUnsupported",
    "KnowledgeBasesDisabled",
    "RemovalConfirmationRequired",
]


class KnowledgeBaseExists(ServiceError):
    status = 409
    code = "KNOWLEDGE_BASE_EXISTS"

    def __init__(self, kb_id: str) -> None:
        super().__init__(f"A knowledge base named {kb_id!r} already exists on this region")


class DependentsAcknowledgementRequired(ServiceError):
    status = 409
    code = "DEPENDENTS_ACKNOWLEDGEMENT_REQUIRED"

    def __init__(self) -> None:
        super().__init__(
            "Saved compositions depend on this knowledge base; "
            "acknowledge dependents before removal"
        )


class KnowledgeBaseArchived(ServiceError):
    status = 409
    code = "KNOWLEDGE_BASE_ARCHIVED"

    def __init__(self, kb_id: str, status: str) -> None:
        super().__init__(
            f"Knowledge base {kb_id!r} is {status.replace('_', ' ')}: restore it before changing it"
        )


class KnowledgeBasesDisabled(ServiceError):
    status = 403
    code = "KNOWLEDGE_BASES_DISABLED"

    def __init__(self) -> None:
        super().__init__("Creating knowledge bases is turned off here (knowledge_bases.enabled)")


class KnowledgeBaseLimit(ServiceError):
    status = 507
    code = "KNOWLEDGE_BASE_LIMIT"

    def __init__(self, limit: int) -> None:
        super().__init__(
            f"This region holds its limit of {limit} knowledge bases "
            "(knowledge_bases.max_pooled): remove one or ask the operator for more"
        )


class ConfiguredKnowledgeBase(ServiceError):
    status = 409
    code = "CONFIGURED_KNOWLEDGE_BASE"

    def __init__(self, kb_id: str) -> None:
        super().__init__(
            f"{kb_id!r} is this region's configured knowledge base; its lifetime is the "
            "deployment's, not a setting"
        )


class KnowledgeBaseScopeUnsupported(ServiceError):
    """A whole-graph surface asked about a pooled knowledge base.

    The graph views (``/graph``, its neighbours, slices, paths and
    diagnostics) are scoped to a pooled knowledge base's sources. The whole
    graph exports and an outline of every source are not, so they answer for
    the configured knowledge base only.
    """

    status = 409
    code = "KNOWLEDGE_BASE_SCOPE_UNSUPPORTED"

    def __init__(self, kb_id: str) -> None:
        super().__init__(
            f"Whole-graph exports and the outline of every source answer for this "
            f"region's configured knowledge base only, not {kb_id!r}: use the graph "
            f"views, or the taxonomy of one of its sources"
        )


class RemovalConfirmationRequired(ServiceError):
    """Removing a knowledge base now, without the grace period, names it twice.

    The grace period is what makes a removal reversible, so skipping it asks
    the caller to type the knowledge base's id again as ``confirm``.
    """

    status = 422
    code = "REMOVAL_CONFIRMATION_REQUIRED"

    def __init__(self, kb_id: str) -> None:
        super().__init__(
            f"Removing {kb_id!r} now cannot be undone: send confirm={kb_id!r} to remove it "
            "without the grace period, or use remove to schedule it"
        )


class KnowledgeBaseRequired(ServiceError):
    """A call on the workspace MCP URL that did not say which knowledge base.

    ``/mcp/workspace`` serves every knowledge base the caller can see (or a
    selection), so a tool that acts on one has to name it: guessing the
    configured one there is how an agent's write lands somewhere it never meant.
    """

    status = 422
    code = "KNOWLEDGE_BASE_REQUIRED"

    def __init__(self, tool: str, choices: list[str] | None = None) -> None:
        among = f" (one of {', '.join(choices)})" if choices else ""
        super().__init__(
            f"{tool} acts on one knowledge base: name it as knowledge_base{among}, "
            "or connect /k/<knowledge base>/mcp to serve just one"
        )


class KnowledgeBaseNotServedHere(ServiceError):
    """A call naming a knowledge base its MCP URL does not serve."""

    status = 403
    code = "KNOWLEDGE_BASE_NOT_SERVED_HERE"

    def __init__(self, kb_id: str, served: list[str]) -> None:
        super().__init__(
            f"This MCP URL serves {', '.join(repr(k) for k in served)}, not {kb_id!r}: "
            f"connect /k/{kb_id}/mcp or /mcp/workspace to reach it"
        )


class CompositionUnsupported(ServiceError):
    """A composed or task knowledge base named by a client that did not opt in.

    Composed knowledge bases are virtual: they have no sources of their own
    and refuse writes. A client written before them would misread one as an
    ordinary knowledge base, so it has to say ``composition_v1`` first.
    """

    status = 422
    code = "COMPOSITION_UNSUPPORTED"

    def __init__(self, kb_id: str) -> None:
        super().__init__(
            f"{kb_id!r} is a composed knowledge base: send X-Pheasant-Capabilities: "
            "composition_v1 (or composition_v1=true) to read it"
        )


class ReadOnlyComposition(ServiceError):
    """A write, or a view compositions do not answer, aimed at a virtual knowledge base."""

    status = 422
    code = "READ_ONLY_COMPOSITION"

    def __init__(self, kb_id: str) -> None:
        super().__init__(
            f"{kb_id!r} is a composed knowledge base: it is read-only here and owns no "
            "sources. Search, ask, list documents or open the graph; change what it "
            "selects in Knowledge Builder"
        )


class TaskExpired(ServiceError):
    """A task knowledge base whose lease has run out or that was ended."""

    status = 410
    code = "TASK_EXPIRED"

    def __init__(self, kb_id: str) -> None:
        super().__init__(f"Task knowledge base {kb_id!r} has expired or was ended")


class ScopeLimitExceeded(ServiceError):
    status = 422
    code = "SCOPE_LIMIT_EXCEEDED"

    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class CompositionChanged(ServiceError):
    """The selection, an origin's access or a revision changed during the call."""

    status = 409
    code = "COMPOSITION_CHANGED"
    retryable = True

    def __init__(self, kb_id: str) -> None:
        super().__init__(
            f"{kb_id!r} changed while this call ran (selection, access or a document "
            "revision): retry"
        )
