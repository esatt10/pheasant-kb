from __future__ import annotations

from pheasant.services.errors import ServiceError

__all__ = [
    "CompositionChanged",
    "CompositionPlanRefused",
    "CompositionUnsupported",
    "ConfiguredKnowledgeBase",
    "DependentsAcknowledgementRequired",
    "ComposedSaveRefused",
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


class CompositionUnsupported(ServiceError):
    status = 422
    code = "COMPOSITION_UNSUPPORTED"

    def __init__(self, kb_id: str) -> None:
        super().__init__(
            f"{kb_id!r} is a composed knowledge base: send X-Pheasant-Capabilities: "
            "composition_v1 (or composition_v1=true) to read it"
        )


class ReadOnlyComposition(ServiceError):
    status = 422
    code = "READ_ONLY_COMPOSITION"

    def __init__(self, kb_id: str) -> None:
        super().__init__(
            f"{kb_id!r} is a composed knowledge base: it is read-only here and owns no "
            "sources. Search, ask, list documents or open the graph; change what it "
            "selects in Knowledge Builder"
        )


class ComposedSaveRefused(ServiceError):
    status = 422
    code = "COMPOSED_SAVE_REFUSED"

    def __init__(self, kb_id: str, limited: list[str]) -> None:
        super().__init__(
            f"{kb_id!r} draws on {len(limited)} knowledge bases that not everyone can open "
            f"({', '.join(limited)}), so there is no one place this can be kept without showing "
            "it to the wrong people. Open one of them to save there"
        )


class CompositionPlanRefused(ServiceError):
    status = 400
    code = "COMPOSITION_PLAN_REFUSED"

    def __init__(self, reason: str) -> None:
        super().__init__(f"Knowledge Builder could not save this composition: {reason}")


class TaskExpired(ServiceError):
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
    status = 409
    code = "COMPOSITION_CHANGED"
    retryable = True

    def __init__(self, kb_id: str) -> None:
        super().__init__(
            f"{kb_id!r} changed while this call ran (selection, access or a document "
            "revision): retry"
        )
