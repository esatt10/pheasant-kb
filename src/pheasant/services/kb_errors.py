from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = [
    "ConfiguredKnowledgeBase",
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
    status = 409
    code = "KNOWLEDGE_BASE_SCOPE_UNSUPPORTED"

    def __init__(self, kb_id: str) -> None:
        super().__init__(
            f"Whole-graph exports and the outline of every source answer for this "
            f"region's configured knowledge base only, not {kb_id!r}: use the graph "
            f"views, or the taxonomy of one of its sources"
        )


class RemovalConfirmationRequired(ServiceError):
    status = 422
    code = "REMOVAL_CONFIRMATION_REQUIRED"

    def __init__(self, kb_id: str) -> None:
        super().__init__(
            f"Removing {kb_id!r} now cannot be undone: send confirm={kb_id!r} to remove it "
            "without the grace period, or use remove to schedule it"
        )


class KnowledgeBaseRequired(ServiceError):
    status = 422
    code = "KNOWLEDGE_BASE_REQUIRED"

    def __init__(self, tool: str, choices: list[str] | None = None) -> None:
        among = f" (one of {', '.join(choices)})" if choices else ""
        super().__init__(
            f"{tool} acts on one knowledge base: name it as knowledge_base{among}, "
            "or connect /k/<knowledge base>/mcp to serve just one"
        )


class KnowledgeBaseNotServedHere(ServiceError):
    status = 403
    code = "KNOWLEDGE_BASE_NOT_SERVED_HERE"

    def __init__(self, kb_id: str, served: list[str]) -> None:
        super().__init__(
            f"This MCP URL serves {', '.join(repr(k) for k in served)}, not {kb_id!r}: "
            f"connect /k/{kb_id}/mcp or /mcp/workspace to reach it"
        )
