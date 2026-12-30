from __future__ import annotations


class ServiceError(ValueError):
    status: int = 400
    code: str = "INVALID_REQUEST"
    retryable: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "error": str(self),
            "code": self.code,
            "retryable": self.retryable,
            "status": self.status,
        }


class UnknownKnowledgeBase(ServiceError):
    status = 404
    code = "UNKNOWN_KNOWLEDGE_BASE"

    def __init__(self, requested: str) -> None:
        super().__init__(f"Unknown knowledge base: {requested}")
        self.requested = requested


class SourceNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_SOURCE"

    def __init__(self, name: str) -> None:
        super().__init__(f"Unknown source: {name}")
        self.name = name


class DocumentNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_DOCUMENT"

    def __init__(self, path: str) -> None:
        super().__init__(f"Unknown document: {path}")
        self.path = path


class NodeNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_NODE"

    def __init__(self, node_id: str) -> None:
        super().__init__(f"Unknown node: {node_id}")
        self.node_id = node_id


class NotPermitted(ServiceError):
    status = 403
    code = "NOT_PERMITTED"

    def __init__(self, detail: str = "Not permitted") -> None:
        super().__init__(detail)


class InvalidRequest(ServiceError):
    status = 422
    code = "INVALID_REQUEST"


class CommandRefused(InvalidRequest):
    code = "COMMAND_REFUSED"


class EmptyQuestion(InvalidRequest):
    status = 400

    def __init__(self) -> None:
        super().__init__("question must not be empty")


class AssistantDisabled(ServiceError):
    status = 403
    code = "ASSISTANT_DISABLED"

    def __init__(self) -> None:
        super().__init__("The assistant is disabled")


class MediaNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_MEDIA"

    def __init__(self, node_id: str) -> None:
        super().__init__(f"No media stored for node: {node_id}")
        self.node_id = node_id


class AnswerNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_ANSWER"

    def __init__(self, answer_id: str) -> None:
        super().__init__(f"No answer is held under id: {answer_id}")
        self.answer_id = answer_id


class ArtifactNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_ARTIFACT"

    def __init__(self, artifact_id: str) -> None:
        super().__init__(f"No artifact is held under id: {artifact_id}")
        self.artifact_id = artifact_id


class ProposalNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_PROPOSAL"

    def __init__(self, proposal_id: str) -> None:
        super().__init__(f"No proposed record is held under id: {proposal_id}")
        self.proposal_id = proposal_id


class ProposalDecided(ServiceError):
    status = 409
    code = "PROPOSAL_DECIDED"

    def __init__(self, proposal_id: str, decision: str) -> None:
        said = {"admitted": "accepted"}.get(decision, decision)
        super().__init__(f"This proposed record was already {said}; a decision is final")
        self.proposal_id = proposal_id


class DraftChanged(ServiceError):
    status = 409
    code = "DRAFT_CHANGED"
    retryable = True

    def __init__(self, revision: int) -> None:
        super().__init__(f"The draft has moved on to revision {revision}; read it again and retry")
        self.revision = revision


class SnapshotNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_SNAPSHOT"

    def __init__(self, snapshot_id: str) -> None:
        super().__init__(f"Unknown snapshot: {snapshot_id}")
        self.snapshot_id = snapshot_id


class SnapshotDrifted(ServiceError):
    status = 409
    code = "SNAPSHOT_DRIFTED"

    def __init__(self, snapshot_id: str, drifted: list[str]) -> None:
        fields = ", ".join(sorted(drifted)) or "unknown"
        super().__init__(
            f"Snapshot {snapshot_id} no longer describes this region: {fields} changed "
            "since it was sealed. Seal a new snapshot, or re-run against the corpus "
            "this one was sealed over."
        )
        self.snapshot_id = snapshot_id
        self.drifted = list(drifted)


class CapabilityUnsupported(ServiceError):
    status = 501
    code = "CAPABILITY_UNSUPPORTED"

    def __init__(self, capability: str, reason: str = "") -> None:
        detail = f"Capability not supported: {capability}"
        if reason:
            detail = f"{detail} ({reason})"
        super().__init__(detail)
        self.capability = capability
        self.reason = reason


class RegionBusy(ServiceError):
    status = 409
    code = "REGION_BUSY"
    retryable = True

    def __init__(self, what: str) -> None:
        super().__init__(f"Busy: {what}")
        self.what = what


class EvidenceUnknown(ServiceError):
    status = 503
    code = "EVIDENCE_UNKNOWN"
    retryable = True

    def __init__(self, skipped: list[str]) -> None:
        super().__init__(
            f"The {', '.join(skipped)} search ran out of time, so what this question finds "
            "is not known; try again shortly"
        )


class AssistantBusy(ServiceError):
    status = 429
    code = "ASSISTANT_BUSY"
    retryable = True

    def __init__(self) -> None:
        super().__init__("Assistant is at its concurrent-answer limit; retry shortly")


class DeepResearchBusy(ServiceError):
    status = 429
    code = "DEEP_RESEARCH_BUSY"
    retryable = True

    def __init__(self) -> None:
        super().__init__(
            "Deep research is at its limit of answers running at once on this server; "
            "retry shortly, or ask without @detailed / @deep for an ordinary answer"
        )


class AssistantDeadline(ServiceError):
    status = 504
    code = "ASSISTANT_DEADLINE_EXCEEDED"
    retryable = True

    def __init__(self) -> None:
        super().__init__("Assistant request deadline exceeded")


class DecisionsNotConfigured(ServiceError):
    status = 503
    code = "DECISIONS_NOT_CONFIGURED"

    def __init__(self, detail: object = "") -> None:
        super().__init__(
            "No Decisions API is configured for this region: set OPENAI_API_KEY (or "
            "assistant.decisions.api_key_env) and leave assistant.decisions.mode on beta or shadow"
            + (f" ({detail})" if detail else "")
        )


class DecisionsUnavailable(ServiceError):
    status = 503
    code = "DECISIONS_UNAVAILABLE"
    retryable = True

    def __init__(self, reason: object) -> None:
        super().__init__(f"The Decisions API did not answer: {reason}")
        self.reason = str(reason)


class KnowledgeBaseFull(ServiceError):
    status = 507
    code = "KNOWLEDGE_BASE_FULL"

    def __init__(self, indexed_bytes: int, limit_gb: float) -> None:
        super().__init__(
            f"This knowledge base holds {indexed_bytes / 1024**3:.2f} GB of indexed content, at "
            f"its {limit_gb:g} GB limit, so nothing more is added. Remove a source or documents "
            "to make room, or ask the operator for more (request_capacity with kind 'storage', "
            "POST /fleet/requests)."
        )
        self.indexed_bytes = indexed_bytes
        self.limit_gb = limit_gb


class UnknownAttachment(ServiceError):
    status = 404
    code = "UNKNOWN_ATTACHMENT"

    def __init__(self, receipt_id: str) -> None:
        super().__init__(f"Unknown attachment: {receipt_id}")
        self.receipt_id = receipt_id


class UnknownJob(ServiceError):
    status = 404
    code = "UNKNOWN_JOB"

    def __init__(self, job_id: str) -> None:
        super().__init__(f"Unknown job: {job_id}")
        self.job_id = job_id


class ExportNotReady(ServiceError):
    status = 409
    code = "EXPORT_NOT_READY"
    retryable = True

    def __init__(self, detail: str) -> None:
        super().__init__(
            f"{detail}; follow it with GET /jobs/{{id}}/wait or MCP wait_for_job, then download it."
        )


class ExportExpired(ServiceError):
    status = 410
    code = "EXPORT_EXPIRED"

    def __init__(self, job_id: str, why: object) -> None:
        super().__init__(
            f"Export {job_id} has no file to download ({why}). Start the export again; "
            "an unchanged one is rebuilt from the index."
        )
        self.job_id = job_id


class LandingZoneUnwritable(ServiceError):
    status = 503
    code = "LANDING_ZONE_UNWRITABLE"

    def __init__(self, directory: object, detail: object = "") -> None:
        message = (
            f"Cannot write the upload landing zone at {directory}: {detail}. "
            "This region serves uploads from a path it cannot write. In the "
            "role-split fleet the api tier mounts /state read-only, so the "
            "landing zone needs its own read-write mount at /state/uploads on "
            "both the api and indexer tiers -- see the `pheasant-uploads` "
            "volume in deploy/compose/docker-compose.scale.yml."
        )
        super().__init__(message)
        self.directory = str(directory)


class LandingServiceUnavailable(ServiceError):
    status = 502
    code = "LANDING_SERVICE_UNAVAILABLE"
    retryable = True

    def __init__(self, detail: object) -> None:
        super().__init__(f"The landing service could not store this submission: {detail}")


class ContaminationRefused(InvalidRequest):
    status = 403
    code = "CORPUS_DENYLISTED"

    def __init__(self, relative: str, pattern: str) -> None:
        super().__init__(
            f"Refused: {relative} matches readiness.corpus_denylist pattern {pattern!r}. "
            "Evaluation artifacts must not enter the searchable corpus."
        )
        self.relative_path = relative
        self.pattern = pattern


class AmbiguousDocument(InvalidRequest):
    status = 409
    code = "AMBIGUOUS_DOCUMENT"

    def __init__(self, name: str, candidates: list[str]) -> None:
        shown = ", ".join(candidates[:5]) + (" …" if len(candidates) > 5 else "")
        super().__init__(
            f"{name} names {len(candidates)} documents ({shown}); name one by its source/path or id"
        )
        self.candidates = candidates


class NotReinstatable(InvalidRequest):
    status = 409
    code = "DOCUMENT_NOT_REINSTATABLE"

    def __init__(self, document: str) -> None:
        super().__init__(
            f"{document} was an uploaded file and removing it deleted it; upload it again"
        )
        self.document = document


class SyncNotRunning(ServiceError):
    status = 409
    code = "SYNC_NOT_RUNNING"

    def __init__(self, source: str) -> None:
        super().__init__(
            f"{source} has no sync running or waiting in the index queue, so there is "
            "nothing to cancel."
        )
        self.source = source


class VoiceNotConfigured(ServiceError):
    status = 503
    code = "VOICE_NOT_CONFIGURED"

    def __init__(self, reason: object) -> None:
        super().__init__(f"Dictation is not available in this region: {reason}")
        self.reason = str(reason)


class VoiceUnavailable(ServiceError):
    status = 502
    code = "VOICE_UNAVAILABLE"
    retryable = True

    def __init__(self, reason: object) -> None:
        super().__init__(f"The transcription service did not start a session: {reason}")
        self.reason = str(reason)


class IdentityNotConfigured(ServiceError):
    status = 404
    code = "IDENTITY_NOT_CONFIGURED"

    def __init__(self) -> None:
        super().__init__(
            "Sign-in with an account is not enabled in this region (security.entra.enabled)"
        )


class SignInFailed(ServiceError):
    status = 401
    code = "SIGN_IN_FAILED"

    def __init__(self, reason: str) -> None:
        super().__init__(f"Sign-in failed: {reason}")
        self.reason = reason


class PersonIdentityRequired(ServiceError):
    status = 403
    code = "PERSON_IDENTITY_REQUIRED"

    def __init__(self) -> None:
        super().__init__(
            "Sign in with your account to manage personal keys; the shared token names no one"
        )


class StateStoreUnavailable(ServiceError):
    status = 503
    code = "STATE_STORE_UNAVAILABLE"
    retryable = True

    def __init__(self, detail: object) -> None:
        super().__init__(
            f"The knowledge base's database did not answer ({detail}). "
            "The statement that failed was not applied; retry the call."
        )


class ConnectionNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_CONNECTION"

    def __init__(self, name: str) -> None:
        super().__init__(f"Unknown connection: {name}")
        self.name = name


class WorkspaceDirectoryUnavailable(ServiceError):
    status = 503
    code = "WORKSPACE_DIRECTORY_UNAVAILABLE"
    retryable = True

    def __init__(self) -> None:
        super().__init__(
            "This region could not read which company you belong to, so nothing was opened. "
            "Retry in a moment."
        )


class ConnectionsUnavailable(ServiceError):
    status = 503
    code = "CONNECTIONS_UNAVAILABLE"


class ConnectionRejected(ServiceError):
    code = "CONNECTION_REJECTED"


class ConnectionInUse(ServiceError):
    status = 409
    code = "CONNECTION_IN_USE"

    def __init__(self, name: str, sources: list[str]) -> None:
        super().__init__(
            f"Connection {name} is what {', '.join(sources)} read with; remove those sources "
            "first, or pass force to remove it anyway (they stop syncing until reconnected)"
        )
        self.sources = sources


class ConnectionForbidden(ServiceError):
    status = 403
    code = "CONNECTION_FORBIDDEN"

    def __init__(self) -> None:
        super().__init__("Only an Admin may connect or remove accounts on this region")


class SignInExpired(ServiceError):
    code = "CONNECTION_SIGN_IN_EXPIRED"


class AccessNotDelegated(ServiceError):
    status = 404
    code = "ACCESS_NOT_DELEGATED"

    def __init__(self) -> None:
        super().__init__(
            "Access to this region is managed by its operator's deployment "
            "(security.entra.delegated_access is off)"
        )


class AccessRoleNotGrantable(ServiceError):
    status = 403
    code = "ACCESS_ROLE_NOT_GRANTABLE"


class AccessGrantNotFound(ServiceError):
    status = 404
    code = "UNKNOWN_ACCESS_GRANT"

    def __init__(self, name: str) -> None:
        super().__init__(f"No access grant for: {name}")


class OrganizationNotConnected(ServiceError):
    status = 404
    code = "ORGANIZATION_NOT_CONNECTED"

    def __init__(self, name: str) -> None:
        super().__init__(
            f"Organization {name} is not connected to this knowledge base; "
            "an Admin connects it with its Microsoft Entra tenant id"
        )


class AccessSuspended(ServiceError):
    status = 403
    code = "ACCESS_SUSPENDED"

    def __init__(self, reason: str | None = None) -> None:
        tail = f" Reason: {reason}" if reason else ""
        super().__init__(
            "Access to this knowledge base is suspended by its operator; "
            "an operator admin can restore it." + tail
        )


class OperatorRequired(ServiceError):
    status = 403
    code = "OPERATOR_REQUIRED"

    def __init__(self, what: str) -> None:
        super().__init__(
            f"Only an operator admin (an Admin the deployment pinned, or the shared token) "
            f"can {what}"
        )


class GapNotFound(ServiceError):
    status, code = 404, "UNKNOWN_GAP"

    def __init__(self, gap_id: str) -> None:
        super().__init__(f"Unknown knowledge gap: {gap_id}")


class KnowledgeGapsDisabled(ServiceError):
    status, code = 409, "KNOWLEDGE_GAPS_DISABLED"


class SpendLimitRefused(ServiceError):
    status = 402
    code = "SPEND_LIMIT_REACHED"


def transient_refusal(exc: BaseException) -> ServiceError | None:
    from pheasant.persistence.pg_liveness import is_disconnect, is_pool_timeout

    if is_pool_timeout(exc):
        return StateStoreUnavailable("no database connection became free in time")
    if is_disconnect(exc):
        return StateStoreUnavailable(f"{type(exc).__name__}: {str(exc).strip()[:200]}")
    return None


def database_exception_types() -> tuple[type[BaseException], ...]:
    from pheasant.persistence import pg_driver

    try:
        import pg8000.exceptions
    except ModuleNotFoundError:
        return (pg_driver.OperationalError,)
    return (pg_driver.OperationalError, pg8000.exceptions.InterfaceError)


from pheasant.services.agent_errors import *  # noqa: E402,F401,F403 (agents)
from pheasant.services.answer_errors import *  # noqa: E402,F401,F403 (conflicts)
from pheasant.services.entity_errors import *  # noqa: E402,F401,F403 (entity registry)
from pheasant.services.guard_errors import *  # noqa: E402,F401,F403 (content guard)
from pheasant.services.history_errors import *  # noqa: E402,F401,F403 (past versions)
from pheasant.services.kb_errors import *  # noqa: E402,F401,F403 (pooled kbs' refusals)
from pheasant.services.live_errors import *  # noqa: E402,F401,F403 (live sources)
from pheasant.services.pack_errors import *  # noqa: E402,F401,F403 (knowledge packs)
from pheasant.services.served_errors import *  # noqa: E402,F401,F403 (serving)
from pheasant.services.speech_errors import *  # noqa: E402,F401,F403 (Listen)
from pheasant.services.stewardship_errors import *  # noqa: E402,F401,F403 (stewardship)
from pheasant.services.workspace_errors import *  # noqa: E402,F401,F403 (workspaces)


class PrivateNeedsRowSecurity(ServiceError):
    status = 409
    code = "PRIVATE_NEEDS_ROW_SECURITY"

    def __init__(self) -> None:
        super().__init__(
            "private needs forced row security: set storage.row_security: true and restart, "
            "or choose owner, members or everyone"
        )


class KnowledgeBaseFrozen(ServiceError):
    status = 423
    code = "KNOWLEDGE_BASE_FROZEN"

    def __init__(self, kb_id: str) -> None:
        super().__init__(
            f"Knowledge base {kb_id} is frozen because its owner's account is disabled. "
            "Restore it or share it to keep it."
        )
        self.kb_id = kb_id
