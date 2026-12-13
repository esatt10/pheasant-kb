"""Refusals the transports translate, rather than a transport's own errors.

An operation cannot raise `HTTPException` — that would put FastAPI inside the
layer both an HTTP server and an MCP server call. It cannot raise the MCP
SDK's `ToolError` either, for the mirror-image reason. So it raises these, and
each adapter maps them to its own vocabulary: a status code on one side, a
`ToolError` at the SDK boundary on the other.

Every one subclasses ``ValueError``. That is deliberate and is what makes this
change safe to land incrementally: `mcp_server/server.py` already translates
`ValueError`/`KeyError` into an informative `ToolError`, and the HTTP surface
already turns them into a 400. A service refusal therefore behaves correctly
on both surfaces from the first commit, and the adapters can be taught the
richer mapping one at a time rather than all at once.

The **message is part of the contract**. "Unknown source: notes" is what an
agent reads when it mistypes a name, and an agent told only that something
failed will retry the same call. The conformance test asserts both surfaces
produce the same text, because two spellings of one refusal is the same defect
as two implementations of one operation, one level down.

**And so is the code.** A message is for a reader; a harness deciding whether
to retry needs something it can branch on, and branching on English is how a
client ends up matching ``"Unknown source"`` with a regex that a reworded
sentence silently breaks. Every refusal therefore carries a stable ``code``
and a ``retryable`` flag, and the two are separate answers to separate
questions: `SNAPSHOT_DRIFTED` is not retryable because repeating the call
cannot help, while `REGION_BUSY` is, and a caller that cannot tell them apart
either gives up on a transient failure or hammers a permanent one. The codes
are public API in the same way tool names are (rule 8) — additive evolution
only.
"""

from __future__ import annotations


class ServiceError(ValueError):
    """Base for every deliberate refusal an operation makes.

    ``status`` is a hint for an HTTP adapter, not a coupling: nothing in the
    layer imports a web framework, and an adapter is free to ignore it.

    ``code`` and ``retryable`` are the machine-readable half of the same
    refusal. They are class attributes rather than constructor arguments so
    that a subclass declares them once and every raise site gets them — a code
    a caller has to remember to pass is a code that is missing from the raise
    that mattered.
    """

    status: int = 400
    #: Stable, screaming-snake identity for this refusal. Public API: a client
    #: branches on it, so it is added to and deprecated, never renamed.
    code: str = "INVALID_REQUEST"
    #: Whether repeating the identical call could succeed. ``False`` for every
    #: refusal about the *request*; ``True`` only where the region is telling
    #: the caller to come back.
    retryable: bool = False

    def as_dict(self) -> dict[str, object]:
        """The refusal as a payload both adapters can marshal.

        One shape, so an agent reading an MCP error and a UI reading an HTTP
        body are looking at the same fields rather than at two renderings a
        reader has to reconcile.
        """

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
    """The caller may not read this artifact.

    Deliberately says nothing about whether it exists: an ACL that
    distinguishes "forbidden" from "absent" is an enumeration oracle.
    """

    status = 403
    code = "NOT_PERMITTED"

    def __init__(self, detail: str = "Not permitted") -> None:
        super().__init__(detail)


class InvalidRequest(ServiceError):
    """A request the operation cannot make sense of."""

    status = 422
    code = "INVALID_REQUEST"


class EmptyQuestion(InvalidRequest):
    """A question with no text. 400, which is what the chat route always said."""

    status = 400

    def __init__(self) -> None:
        super().__init__("question must not be empty")


class AssistantDisabled(ServiceError):
    """``assistant.enabled`` is off, on every surface that answers questions.

    Before answering moved into the service layer only HTTP refused; the MCP
    tool answered anyway, so the setting an operator turned off to stop the
    region calling a model was a setting agents walked around.
    """

    status = 403
    code = "ASSISTANT_DISABLED"

    def __init__(self) -> None:
        super().__init__("The assistant is disabled")


class MediaNotFound(ServiceError):
    """No stored bytes for this node: not an image, or never captured."""

    status = 404
    code = "UNKNOWN_MEDIA"

    def __init__(self, node_id: str) -> None:
        super().__init__(f"No media stored for node: {node_id}")
        self.node_id = node_id


class AnswerNotFound(ServiceError):
    """No streamed answer under this id for this caller: expired, or never asked.

    One answer for both, like `NotPermitted`: an id another principal asked
    under reads exactly as one nobody did.
    """

    status = 404
    code = "UNKNOWN_ANSWER"

    def __init__(self, answer_id: str) -> None:
        super().__init__(f"No answer is held under id: {answer_id}")
        self.answer_id = answer_id


class ArtifactNotFound(ServiceError):
    """No kept artifact under this id for this caller, or it was deleted.

    The same refusal for another principal's artifact, as `NotPermitted` reasons.
    """

    status = 404
    code = "UNKNOWN_ARTIFACT"

    def __init__(self, artifact_id: str) -> None:
        super().__init__(f"No artifact is held under id: {artifact_id}")
        self.artifact_id = artifact_id


class SnapshotNotFound(ServiceError):
    """A snapshot id this region has never sealed."""

    status = 404
    code = "UNKNOWN_SNAPSHOT"

    def __init__(self, snapshot_id: str) -> None:
        super().__init__(f"Unknown snapshot: {snapshot_id}")
        self.snapshot_id = snapshot_id


class SnapshotDrifted(ServiceError):
    """The corpus no longer digests to the snapshot the caller pinned.

    The refusal *is* the immutability guarantee. This region does not hold old
    versions of its corpus, so it cannot serve a sealed snapshot's results
    after the corpus behind it has moved. What it can do — and what a scored
    experiment actually needs — is never answer such a query with a *different*
    corpus while claiming it is the same one. So a pinned search verifies the
    manifest and refuses on drift rather than silently answering.

    Not retryable: the corpus will not move back, and a caller that retries is
    a caller that has not been told what happened.
    """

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
    """A capability this build does not have, named as such.

    Distinct from `InvalidRequest` on purpose: a harness's preflight has to
    separate "you called it wrongly" from "this region cannot do that at all",
    and the second is a build decision the caller cannot fix by changing its
    arguments.
    """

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
    """Another holder owns the lease this operation needs.

    The one retryable refusal in this module, which is the whole reason
    ``retryable`` is a field rather than something a caller infers from the
    status code: 409 is also what `SnapshotDrifted` returns, and retrying that
    one forever is exactly the behaviour the flag exists to prevent.
    """

    status = 409
    code = "REGION_BUSY"
    retryable = True

    def __init__(self, what: str) -> None:
        super().__init__(f"Busy: {what}")
        self.what = what


class AssistantBusy(ServiceError):
    """All configured answer slots are occupied on this serving process."""

    status = 429
    code = "ASSISTANT_BUSY"
    retryable = True

    def __init__(self) -> None:
        super().__init__("Assistant is at its concurrent-answer limit; retry shortly")


class DeepResearchBusy(ServiceError):
    """This process's deep-research slots (``max_concurrent_deep_answers``) are full."""

    status = 429
    code = "DEEP_RESEARCH_BUSY"
    retryable = True

    def __init__(self) -> None:
        super().__init__(
            "Deep research is at its limit of answers running at once on this server; "
            "retry shortly, or ask without @detailed / @deep for an ordinary answer"
        )


class AssistantDeadline(ServiceError):
    """The answer request exceeded its configured end-to-end budget."""

    status = 504
    code = "ASSISTANT_DEADLINE_EXCEEDED"
    retryable = True

    def __init__(self) -> None:
        super().__init__("Assistant request deadline exceeded")


class DecisionsNotConfigured(ServiceError):
    """``assess_evidence`` has no Decisions API to ask in this deployment.

    Not retryable: no OpenAI key reaches ``assistant.decisions`` or its mode is
    ``off``, and asking again changes neither. Split from
    `DecisionsUnavailable` for the reason `LandingZoneUnwritable` is split from
    `LandingServiceUnavailable`: one is a setting to change, the other a
    service that was down.
    """

    status = 503
    code = "DECISIONS_NOT_CONFIGURED"

    def __init__(self, detail: object = "") -> None:
        super().__init__(
            "No Decisions API is configured for this region: set OPENAI_API_KEY (or "
            "assistant.decisions.api_key_env) and leave assistant.decisions.mode on beta or shadow"
            + (f" ({detail})" if detail else "")
        )


class DecisionsUnavailable(ServiceError):
    """The Decisions API was asked and did not answer usably (beta endpoint)."""

    status = 503
    code = "DECISIONS_UNAVAILABLE"
    retryable = True

    def __init__(self, reason: object) -> None:
        super().__init__(f"The Decisions API did not answer: {reason}")
        self.reason = str(reason)


class KnowledgeBaseFull(ServiceError):
    """The knowledge base is at the size limit its operator set.

    Not retryable: sending the same content again changes nothing. What does
    is removing content, or the operator raising the limit -- which is theirs
    to decide, so the message says how to ask.
    """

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
    """A question named a receipt it may not read. One answer for unknown,
    another person's and rejected, so a refusal never confirms that someone
    else submitted a file."""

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
    """The export is still being written. Retryable: wait for its job."""

    status = 409
    code = "EXPORT_NOT_READY"
    retryable = True

    def __init__(self, detail: str) -> None:
        super().__init__(
            f"{detail}; follow it with GET /jobs/{{id}}/wait or MCP wait_for_job, then download it."
        )


class ExportExpired(ServiceError):
    """The export's file is gone (failed, or cleaned up): start it again."""

    status = 410
    code = "EXPORT_EXPIRED"

    def __init__(self, job_id: str, why: object) -> None:
        super().__init__(
            f"Export {job_id} has no file to download ({why}). Start the export again; "
            "an unchanged one is rebuilt from the index."
        )
        self.job_id = job_id


class LandingZoneUnwritable(ServiceError):
    """Submitted bytes have nowhere to land in this deployment.

    Manual ingestion -- the UI drop zone, an agent's `ingest_submit`, a
    readiness probe's scratch source -- writes into
    ``<state_path>/uploads/<source>`` before anything else happens, and then
    registers that directory as an ordinary source. A deployment that mounts
    that path read-only fails at the first ``mkdir`` with an errno, which is
    both unactionable and, as a bare 500, indistinguishable from a crash.

    It has its own type because none of the existing ones is honest about it.
    It is not `InvalidRequest`: the request was fine and resubmitting a smaller
    or differently-named file changes nothing. It is not `CapabilityUnsupported`
    either, which says *this build cannot*; this build can, and one deployment
    of it cannot, which is the distinction an operator needs to be pointed at a
    mount rather than at a version.

    Not retryable. The identical call cannot succeed until somebody changes a
    volume, so a harness that retries is a harness filling a log.
    """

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
    """The tier that writes submitted bytes could not be reached.

    Distinct from `LandingZoneUnwritable`, and the pair is the clearest example
    in this module of why ``retryable`` is a field rather than something a
    caller infers. Both mean "your document is not stored". One is a mount an
    operator has to change and will fail identically forever; this one is a
    process that was not answering a moment ago and may be answering now. A
    client that cannot tell them apart either gives up on a restart or hammers
    a misconfiguration.
    """

    status = 502
    code = "LANDING_SERVICE_UNAVAILABLE"
    retryable = True

    def __init__(self, detail: object) -> None:
        super().__init__(f"The landing service could not store this submission: {detail}")


class ContaminationRefused(InvalidRequest):
    """A write matching ``readiness.corpus_denylist``.

    Its own type because a harness has to tell this apart from an ordinary
    validation failure: a rejected oversized file is a file to shrink, and this
    is a file that must never be in the corpus at all. Reporting both as
    `INVALID_REQUEST` would let a contamination refusal be retried with a
    smaller payload.
    """

    status = 403
    code = "CORPUS_DENYLISTED"

    def __init__(self, relative: str, pattern: str) -> None:
        super().__init__(
            f"Refused: {relative} matches readiness.corpus_denylist pattern {pattern!r}. "
            "Evaluation artifacts must not enter the searchable corpus."
        )
        self.relative_path = relative
        self.pattern = pattern


class ContentGuardBlocked(InvalidRequest):
    """A submission whose text the content guard's policy blocks.

    Its own code, like ``CORPUS_DENYLISTED``, because a caller has to tell a
    document that must not enter this knowledge base as it stands (remove the
    sensitive value, or ask an Admin to change the policy) from a malformed
    request. The message names what was found, never the value.
    """

    status = 403
    code = "CONTENT_GUARD_BLOCKED"

    def __init__(self, relative: str, detectors: list[str]) -> None:
        super().__init__(
            f"Refused: {relative} holds sensitive content this knowledge base blocks "
            f"({', '.join(sorted(set(detectors))) or 'policy'}). Remove it and submit again, "
            "or ask an Admin to change the content guard policy."
        )
        self.relative_path = relative
        self.detectors = sorted(set(detectors))


class AmbiguousDocument(InvalidRequest):
    """A name that matches several documents, given to an operation that changes one.

    A search may leave out every ``deploy.md`` a name matches; removing them
    all because a name was short is not a reading anybody intended.
    """

    status = 409
    code = "AMBIGUOUS_DOCUMENT"

    def __init__(self, name: str, candidates: list[str]) -> None:
        shown = ", ".join(candidates[:5]) + (" …" if len(candidates) > 5 else "")
        super().__init__(
            f"{name} names {len(candidates)} documents ({shown}); name one by its source/path or id"
        )
        self.candidates = candidates


class NotReinstatable(InvalidRequest):
    """An archived document that cannot come back: an upload, whose bytes were deleted."""

    status = 409
    code = "DOCUMENT_NOT_REINSTATABLE"

    def __init__(self, document: str) -> None:
        super().__init__(
            f"{document} was an uploaded file and removing it deleted it; upload it again"
        )
        self.document = document


class SyncNotRunning(ServiceError):
    """A cancel for a source with no sync running or waiting.

    Refused rather than remembered: a request held until the next sync started
    would stop work somebody asked for later, which is the opposite of what
    the first caller wanted. A sync still waiting in the index queue *is*
    reached (`sync/request_ledger.py`), so this answer means there is truly
    nothing to stop.
    """

    status = 409
    code = "SYNC_NOT_RUNNING"

    def __init__(self, source: str) -> None:
        super().__init__(
            f"{source} has no sync running or waiting in the index queue, so there is "
            "nothing to cancel."
        )
        self.source = source


class VoiceNotConfigured(ServiceError):
    """Dictation was asked for and nothing here can mint a transcription session.

    Not retryable: no OpenAI key reaches ``assistant.voice``, or it (or the
    assistant) is off, and asking again changes none of that. Split from
    `VoiceUnavailable` the way `DecisionsNotConfigured` is split from
    `DecisionsUnavailable`: one is a setting to change, the other a provider
    that did not answer.
    """

    status = 503
    code = "VOICE_NOT_CONFIGURED"

    def __init__(self, reason: object) -> None:
        super().__init__(f"Dictation is not available in this region: {reason}")
        self.reason = str(reason)


class VoiceUnavailable(ServiceError):
    """The transcription provider was asked for a session and did not mint one."""

    status = 502
    code = "VOICE_UNAVAILABLE"
    retryable = True

    def __init__(self, reason: object) -> None:
        super().__init__(f"The transcription service did not start a session: {reason}")
        self.reason = str(reason)


class IdentityNotConfigured(ServiceError):
    """Sign-in with Microsoft was asked for and this region has it off.

    A 404 rather than a 503: the feature is not part of this region, the same
    answer a build without it would give. ``security.entra`` turns it on.
    """

    status = 404
    code = "IDENTITY_NOT_CONFIGURED"

    def __init__(self) -> None:
        super().__init__(
            "Sign-in with Microsoft is not enabled in this region (security.entra.enabled)"
        )


class SignInFailed(ServiceError):
    """A sign-in round trip ended without an identity this region admits.

    The message says which step failed and never what a token contained: a
    refusal is read by whoever is signing in, who may not be who they claim.
    """

    status = 401
    code = "SIGN_IN_FAILED"

    def __init__(self, reason: str) -> None:
        super().__init__(f"Sign-in failed: {reason}")
        self.reason = reason


class PersonIdentityRequired(ServiceError):
    """An operation that belongs to a signed-in person, asked by a credential.

    Minting a personal key ties the key to someone; the shared token names
    no one, so it cannot mint one.
    """

    status = 403
    code = "PERSON_IDENTITY_REQUIRED"

    def __init__(self) -> None:
        super().__init__(
            "Sign in with Microsoft to manage personal keys; the shared token names no one"
        )


class StateStoreUnavailable(ServiceError):
    """The region's database did not answer this call.

    A connection that dropped, a server restarting, a pool with nothing free.
    It says nothing about the request, so it is retryable -- and it is a
    refusal rather than a crash so its reason reaches the caller: through the
    MCP SDK an unexpected exception is a bare "Error executing tool", and on
    Azure that is what every write after an idle spell returned, five in a
    row, while an agent concluded the region was refusing what it asked for.
    """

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


class ConnectionsUnavailable(ServiceError):
    """This process cannot seal or open connected accounts: it holds no key.

    Not retryable: an operator has to give the process the key (or a writable
    ``/state``), and repeating the call changes neither.
    """

    status = 503
    code = "CONNECTIONS_UNAVAILABLE"


class ConnectionRejected(ServiceError):
    """The service said the token, key or sign-in is not valid; nothing was stored."""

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
    """Connecting an account is an administrator's act on a region that has roles."""

    status = 403
    code = "CONNECTION_FORBIDDEN"

    def __init__(self) -> None:
        super().__init__("Only an Admin may connect or remove accounts on this region")


class SignInExpired(ServiceError):
    """A service's sign-in came back with a state this region is not waiting for."""

    code = "CONNECTION_SIGN_IN_EXPIRED"


class AccessNotDelegated(ServiceError):
    """Access was asked to be changed in a region whose operator holds it.

    A 404, like a feature that is off: ``security.entra.delegated_access``
    moves granting into the region, and without it a role comes from the
    deployment (Terraform's assignments or a token's claims).
    """

    status = 404
    code = "ACCESS_NOT_DELEGATED"

    def __init__(self) -> None:
        super().__init__(
            "Access to this region is managed by its operator's deployment "
            "(security.entra.delegated_access is off)"
        )


class AccessRoleNotGrantable(ServiceError):
    """A role above what the caller may hand out, or a grant above their own.

    An Admin grants Admin, Contributor and Reader; a Contributor grants
    Contributor and Reader, in their own organization; a Reader grants nothing.
    """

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
    """An operator admin turned the knowledge base's kill switch on.

    Every request is refused but an operator admin's, who can turn it off
    (``services/region_controls.py``). Not retryable: nothing the caller does
    changes it.
    """

    status = 403
    code = "ACCESS_SUSPENDED"

    def __init__(self, reason: str | None = None) -> None:
        tail = f" Reason: {reason}" if reason else ""
        super().__init__(
            "Access to this knowledge base is suspended by its operator; "
            "an operator admin can restore it." + tail
        )


class OperatorRequired(ServiceError):
    """A control only the region's operator holds, asked for by someone else."""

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
    """The gaps queue reads the interaction ledger; one of the two is off."""

    status, code = 409, "KNOWLEDGE_GAPS_DISABLED"


class SpendLimitRefused(ServiceError):
    """The month's model spend is at its limit (``telemetry/spend.py``).

    The service layer's spelling of ``spend.SpendLimitReached``, raised before
    an operation starts spending; the wires raise that one mid-call, and both
    carry this code.
    """

    status = 402
    code = "SPEND_LIMIT_REACHED"


def transient_refusal(exc: BaseException) -> ServiceError | None:
    """The retryable refusal ``exc`` amounts to, or ``None`` if it is not one.

    Called by both transports for an exception no operation translated, so a
    database failure reads the same on each. A server error with a SQLSTATE
    (a constraint, bad SQL) is not transient and stays a crash.
    """

    from pheasant.persistence.pg_liveness import is_disconnect, is_pool_timeout

    if is_pool_timeout(exc):
        return StateStoreUnavailable("no database connection became free in time")
    if is_disconnect(exc):
        return StateStoreUnavailable(f"{type(exc).__name__}: {str(exc).strip()[:200]}")
    return None


def database_exception_types() -> tuple[type[BaseException], ...]:
    """The exception classes `transient_refusal` may translate, for an adapter
    that registers handlers by type: the driver's connection failures (a
    pool timeout among them) and pg8000's own, should one escape untranslated."""

    from pheasant.persistence import pg_driver

    try:
        import pg8000.exceptions
    except ModuleNotFoundError:
        return (pg_driver.OperationalError,)
    return (pg_driver.OperationalError, pg8000.exceptions.InterfaceError)


from pheasant.services.answer_errors import *  # noqa: E402,F401,F403 (conflicts)
from pheasant.services.kb_errors import *  # noqa: E402,F401,F403 (pooled kbs' refusals)
from pheasant.services.live_errors import *  # noqa: E402,F401,F403 (live sources)
