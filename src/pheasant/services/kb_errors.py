"""Refusals of the pooled knowledge bases (``services/knowledge_bases.py``).

Their own module because ``services/errors.py`` sits at its size budget. That
module re-exports them at its end, so the readiness contract's refusal-code
table, derived from it, still lists every one. Import them from
``pheasant.services.errors``, never from here: this module imports that one.
"""

from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = [
    "ConfiguredKnowledgeBase",
    "KnowledgeBaseArchived",
    "KnowledgeBaseExists",
    "KnowledgeBaseLimit",
    "KnowledgeBaseScopeUnsupported",
    "KnowledgeBasesDisabled",
    "RemovalConfirmationRequired",
]


class KnowledgeBaseExists(ServiceError):
    status = 409
    code = "KNOWLEDGE_BASE_EXISTS"

    def __init__(self, kb_id: str) -> None:
        super().__init__(f"A knowledge base named {kb_id!r} already exists on this region")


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
