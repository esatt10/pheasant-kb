"""Ask as you add: files attached to a question, read before they are indexed.

Adding a document and asking about it used to be two moves with a wait
between them: submit, wait for the sync, then ask. On a fleet the wait is the
indexer's, and an agent that asked at once got an answer that did not know
the file existed. Here a question names the receipts of files it just added
(``attachments``) and the answer reads them now.

Nothing here is a second ingestion path. A file is added through
``services.ingestion.submit`` (receipted, denylist and size checked), lands in
the ``uploads`` source the UI's drop zone uses, and is indexed by the ordinary
sync. What this module adds is the interval before that sync: each attachment
not yet indexed is parsed with the pipeline's own reader (``parse_file``: the
extractor and the chunk planner), its chunks are ranked for each search of the
answer with ``document_assembly.question_anchors``, and the best are offered
beside the search's hits, labelled ``added just now, not yet indexed``. Only
the person who submitted a receipt can attach it, because the read reaches a
file the index has not yet put under any rule.

Once every attachment is indexed, :func:`confirm` re-runs the search as the
asker: if each attachment the answer cited is now found by the index, the
answer stands (``confirmed``, no model call); otherwise the question is asked
once more (``updated``). It is stateless, so any replica can answer it.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any

from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest, UnknownAttachment

logger = logging.getLogger(__name__)

#: The source attachments land in: the UI drop zone's, so an attachment and a
#: dropped file are the same kind of document once indexed.
SOURCE = "uploads"
#: The largest file read before it is indexed. A larger one is answered from
#: the index once its sync finishes (PERF-1: a 10 MB file reads in under 2 s).
READ_NOW_MAX_BYTES = 10 * 1024 * 1024
#: Receipts one question may attach.
MAX_ATTACHMENTS = 20
#: Parsed attachments kept per process, by content hash.
_CACHE_SIZE = 32

PENDING = "pending"
CONFIRMED = "confirmed"
UPDATED = "updated"


@dataclass(frozen=True)
class Attachment:
    """One receipt a question named, and how it can be read now.

    ``state`` is ``indexed`` (the index holds these bytes), ``reading`` (read
    from its landed file for this answer) or ``waiting`` (not readable before
    it is indexed: too large, a picture or recording, or not on this replica's
    disk), with ``reason`` saying which.
    """

    receipt_id: str
    relative_path: str
    source_name: str
    artifact_id: str
    content_sha256: str
    path: str
    state: str
    reason: str | None = None

    def as_dict(self) -> dict[str, Any]:
        out = {
            "receipt_id": self.receipt_id,
            "relative_path": self.relative_path,
            "source_name": self.source_name,
            "artifact_id": self.artifact_id,
            "state": self.state,
        }
        if self.reason:
            out["reason"] = self.reason
        return out


def receipt_ids(raw: Any) -> list[str]:
    """The receipt ids a request named, deduplicated, or a refusal."""

    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list | tuple):
        raise InvalidRequest("attachments must be a list of receipt ids")
    ids = list(dict.fromkeys(str(item).strip() for item in raw if str(item or "").strip()))
    if len(ids) > MAX_ATTACHMENTS:
        raise InvalidRequest(f"A question can attach at most {MAX_ATTACHMENTS} files")
    return ids


def resolve(context: ServiceContext, raw: Any, knowledge_base: str | None) -> list[Attachment]:
    """Each named receipt as an :class:`Attachment`, or ``UnknownAttachment``.

    A receipt that does not exist, belongs to someone else, or was rejected is
    refused with the same error: telling a caller "that receipt is someone
    else's" would confirm it exists. Read-only, so ``admit`` can call it before
    a stream opens.
    """

    ids = receipt_ids(raw)
    if not ids:
        return []
    from pheasant.persistence import receipts as receipt_ledger
    from pheasant.security import corpus_policy
    from pheasant.services import ingestion

    kb_id = context.knowledge_base(knowledge_base)
    denylist = corpus_policy.denylist_of(context.config)
    found: list[Attachment] = []
    for receipt_id in ids:
        receipt = receipt_ledger.by_id(context.state, kb_id, receipt_id)
        if receipt is None or not _owned(receipt) or receipt.get("disposition") == "rejected":
            raise UnknownAttachment(receipt_id)
        detail = receipt.get("detail") or {}
        relative = str(detail.get("relative_path") or "")
        # The denylist may have grown since the file was accepted: refused
        # before anything reads it, on this door as on every other.
        ingestion.check_denylist(relative, denylist)
        found.append(_attachment(context, receipt, relative, str(detail.get("path") or "")))
    return found


def _owned(receipt: dict[str, Any]) -> bool:
    from pheasant.security.identity import current_identity

    identity = current_identity()
    caller = identity.principal if identity is not None else None
    owner = (receipt.get("detail") or {}).get("submitted_by")
    return (owner or None) == (caller or None)


def _attachment(
    context: ServiceContext, receipt: dict[str, Any], relative: str, path: str
) -> Attachment:
    base = {
        "receipt_id": str(receipt.get("receipt_id")),
        "relative_path": relative,
        "source_name": str(receipt.get("source_name") or SOURCE),
        "artifact_id": str(receipt.get("artifact_id") or ""),
        "content_sha256": str(receipt.get("content_sha256") or ""),
        "path": path,
    }
    rows = context.state.rows("SELECT sha256 FROM artifacts WHERE id=?", (base["artifact_id"],))
    if rows and str(rows[0]["sha256"] or "") == base["content_sha256"]:
        return Attachment(**base, state="indexed")
    return Attachment(**base, **_readable(path))


def _readable(path: str) -> dict[str, Any]:
    from pheasant.ingestion.content_types import DOCUMENT_EXTENSIONS, is_text_file

    target = Path(path)
    if not (is_text_file(target) or target.suffix.lower() in DOCUMENT_EXTENSIONS):
        return {"state": "waiting", "reason": "answered once indexed: not a text document"}
    try:
        size = target.stat().st_size
    except OSError:
        return {"state": "waiting", "reason": "answered once indexed: not readable here yet"}
    if size > READ_NOW_MAX_BYTES:
        return {"state": "waiting", "reason": "answered once indexed: larger than 10 MB"}
    return {"state": "reading"}


def ensure_indexing(context: ServiceContext, attachments: list[Attachment]) -> list[str]:
    """Register each attachment's source and start its sync, where needed.

    An attachment added with :func:`add` already has a sync under way; one
    submitted through ``submit_documents`` names a source nobody may sync, so
    a source that is not configured is registered and synced, and one that is
    configured and not running gets an incremental sync. Returns the sources
    a sync was started for.
    """

    from pheasant.services import ingestion
    from pheasant.sync import cancellation

    started: list[str] = []
    for name in dict.fromkeys(a.source_name for a in attachments if a.state != "indexed"):
        configured = any(s.name == name for s in context.config.sources)
        if not configured:
            ingestion.register_landing_source(
                context.config, context.state, name, context.landing_zone().directory(name)
            )
        elif cancellation.running(context.state, name) is not None:
            continue
        try:
            archive_start(context, name)
            started.append(name)
        except Exception:  # noqa: BLE001 - the answer reads the file either way
            logger.warning("could not start a sync of %s for an attachment", name, exc_info=True)
    return started


def add(
    context: ServiceContext,
    items: list[Any],
    knowledge_base: str | None = None,
    *,
    source_name: str = SOURCE,
) -> dict[str, Any]:
    """Add files to ask about: the one move behind the composer's attach.

    ``services.ingestion.submit`` (receipts, denylist, size limit), then the
    source registered and its sync started. The receipts' ids are what a
    question names as ``attachments``.
    """

    from pheasant.services import ingestion

    result = ingestion.submit(
        context,
        ingestion.SubmissionRequest(
            items=list(items), source_name=source_name, knowledge_base=knowledge_base
        ),
    )
    ingestion.register_landing_source(
        context.config, context.state, result["source_name"], result["directory"]
    )
    syncing = False
    if result["accepted"]:
        try:
            outcome = archive_start(context, result["source_name"])
            syncing = bool(outcome)
        except Exception:  # noqa: BLE001 - a question can still read them
            logger.warning("could not start a sync after adding attachments", exc_info=True)
    return {
        **result,
        "attachments": [receipt["receipt_id"] for receipt in result["accepted"]],
        "syncing": syncing,
        "next": "ask with these receipt ids as attachments; no need to wait for the sync",
    }


def archive_start(context: ServiceContext, source: str) -> dict[str, Any]:
    from pheasant.services import archive

    return archive._indexing(context).start_sync(source)


# ---------------------------------------------------------------------------
# Reading before indexing.
# ---------------------------------------------------------------------------

_PARSED: OrderedDict[tuple[str, str, str], list[Any]] = OrderedDict()
_PARSED_LOCK = threading.Lock()


class Reader:
    """The attachments of one question that are read now, offered per search.

    Handed to the answering retriever (``PheasantRetriever(attachments=)``),
    which asks :meth:`hits` beside every search and puts these first. Parsed
    once per content hash per process, so a follow-up question costs nothing.
    """

    def __init__(self, context: ServiceContext, attachments: list[Attachment]) -> None:
        self.context = context
        self.attachments = attachments
        self.items = [a for a in attachments if a.state == "reading"]
        self.offered: dict[str, int] = {}
        self.failed: dict[str, str] = {}

    def __bool__(self) -> bool:
        return bool(self.items)

    def chunks(self, attachment: Attachment) -> list[Any]:
        key = (attachment.content_sha256, attachment.source_name, attachment.relative_path)
        with _PARSED_LOCK:
            if key in _PARSED:
                _PARSED.move_to_end(key)
                return _PARSED[key]
        try:
            chunks = _parse(self.context, attachment)
        except Exception as exc:  # noqa: BLE001 - unreadable now is answered once indexed
            logger.warning("could not read attachment %s", attachment.receipt_id, exc_info=True)
            self.failed[attachment.receipt_id] = str(exc) or type(exc).__name__
            return []
        with _PARSED_LOCK:
            _PARSED[key] = chunks
            while len(_PARSED) > _CACHE_SIZE:
                _PARSED.popitem(last=False)
        return chunks

    def hits(self, query: str, limit: int = 4) -> list[dict[str, Any]]:
        """The attachments' best chunks for ``query``, as search hits."""

        if not self.items:
            return []
        from pheasant.assistant.chat import ATTACHMENT_LABEL
        from pheasant.assistant.document_assembly import question_terms
        from pheasant.search.text_store import QUERY_STOPWORDS

        terms = question_terms(query, QUERY_STOPWORDS)
        per_file = max(1, limit // len(self.items))
        ranked: list[list[dict[str, Any]]] = []
        for attachment in self.items:
            chunks = self.chunks(attachment)
            if not chunks:
                continue
            ranked.append(
                [
                    _hit(attachment, chunks[index], rank, ATTACHMENT_LABEL)
                    for rank, index in enumerate(rank_chunks(chunks, terms, per_file))
                ]
            )
        out: list[dict[str, Any]] = []
        # Round-robin, so one long file does not crowd out a second one.
        for position in range(max((len(group) for group in ranked), default=0)):
            for group in ranked:
                if position < len(group):
                    out.append(group[position])
        out = out[: max(1, limit)]
        for hit in out:
            self.offered[hit["receipt_id"]] = self.offered.get(hit["receipt_id"], 0) + 1
        return out

    def describe(self) -> list[dict[str, Any]]:
        """Each attachment, with whether this answer read it."""

        described = []
        for attachment in self.attachments:
            entry = attachment.as_dict()
            if attachment.state == "reading":
                entry["read"] = attachment.receipt_id in self.offered
                if attachment.receipt_id in self.failed:
                    entry["state"] = "waiting"
                    entry["reason"] = "answered once indexed: could not be read yet"
            described.append(entry)
        return described


def rank_chunks(chunks: list[Any], terms: list[str], limit: int) -> list[int]:
    """Positions of the chunks that best answer the question, best first.

    ``question_anchors`` over the file's own chunks (the same ranking an
    excerpted indexed document gets), filled from the top of the file when
    the question names nothing rare in it.
    """

    from pheasant.assistant.document_assembly import question_anchors

    if not chunks:
        return []
    chosen: list[int] = []
    if terms and len(chunks) > 1:
        texts = [str(chunk.text).lower() for chunk in chunks]
        counts = [[text.count(term) for term in terms] for text in texts]
        lengths = [len(text.split()) for text in texts]
        chosen = question_anchors(counts, lengths, set(), limit=limit)
    for index in range(len(chunks)):
        if len(chosen) >= limit:
            break
        if index not in chosen:
            chosen.append(index)
    return chosen[:limit]


def _hit(attachment: Attachment, chunk: Any, rank: int, label: str) -> dict[str, Any]:
    return {
        "node_id": f"attachment:{attachment.receipt_id}",
        "chunk_id": f"attachment:{attachment.receipt_id}:{chunk.index}",
        "title": PurePosixPath(attachment.relative_path).name or attachment.relative_path,
        "relative_path": attachment.relative_path,
        "source_id": attachment.source_name,
        "type": "attachment",
        "score": 1.0 / (1 + rank),
        "heading_path": list(chunk.heading_path or []) or None,
        "summary": label,
        "chunks": [{"text_preview": chunk.text}],
        "origin": "attachment",
        "receipt_id": attachment.receipt_id,
    }


def _parse(context: ServiceContext, attachment: Attachment) -> list[Any]:
    from pheasant.config.schema import PheasantConfig
    from pheasant.ingestion.extractor import extractor_from_config
    from pheasant.ingestion.pipeline import parse_file

    path = Path(attachment.path)
    depth = len(PurePosixPath(attachment.relative_path).parts)
    root = path.parents[depth - 1] if depth >= 1 else path.parent
    source = (
        next((s for s in context.config.sources if s.name == attachment.source_name), None)
        or PheasantConfig.model_validate(
            {
                "sources": [
                    {
                        "name": attachment.source_name,
                        "type": "document_folder",
                        "path": str(root),
                        "include": ["**/*"],
                    }
                ]
            }
        ).sources[0]
    )
    source = replace(source, path=root)
    parsed = parse_file(
        source, path, extractor=extractor_from_config(context.config, source=source)
    )
    return list(parsed.chunks) if parsed is not None else []


def reader(context: ServiceContext, raw: Any, knowledge_base: str | None) -> Reader | None:
    """The :class:`Reader` for a question's attachments (``None`` without any).

    Starts the indexing an attachment still needs, so a question is the only
    move an agent has to make after adding a file.
    """

    attachments = resolve(context, raw, knowledge_base)
    if not attachments:
        return None
    ensure_indexing(context, attachments)
    return Reader(context, attachments)


def outcome(found: Reader | None, payload: dict[str, Any]) -> None:
    """``attachments`` and ``confirmation`` on an answer that had any."""

    if found is None:
        return
    payload["attachments"] = found.describe()
    cited = sorted(
        {
            str(citation.get("receipt_id"))
            for citation in payload.get("citations") or []
            if citation.get("origin") == "attachment" and citation.get("receipt_id")
        }
    )
    pending = [a.receipt_id for a in found.attachments if a.state != "indexed"]
    payload["confirmation"] = (
        {
            "status": PENDING,
            "receipts": pending,
            "cited": cited,
            "next": (
                "once indexed (wait_for_sync on the attachments' source, or "
                "POST /assistant/attachments/confirm), ask again with the same "
                "attachments to read them from the index"
            ),
        }
        if pending
        else {"status": CONFIRMED, "receipts": [], "cited": cited}
    )


# ---------------------------------------------------------------------------
# Confirmation.
# ---------------------------------------------------------------------------


def confirm(
    context: ServiceContext,
    request: Any,
    cited: list[str] | None,
    *,
    ask: Any,
) -> dict[str, Any]:
    """Whether an answer read before indexing still stands, now that it is indexed.

    ``request`` is the original ``AnswerRequest`` (with its ``attachments``),
    ``cited`` the receipt ids its answer cited, and ``ask`` how to answer it
    again. ``pending`` while any attachment is not yet indexed (no search);
    then the question is searched as the asker, and the answer is
    ``confirmed`` when the index finds every cited attachment (no model call)
    or ``updated`` with a fresh answer when it does not.
    """

    from dataclasses import replace

    from pheasant.security.authorization import require_permission, scoped_principal

    require_permission("knowledge.use")
    principal, groups = scoped_principal(request.principal, request.principal_groups)
    request = replace(request, principal=principal, principal_groups=groups)
    attachments = resolve(context, request.attachments, request.knowledge_base)
    if not attachments:
        raise InvalidRequest("Nothing to confirm: the question named no attachments")
    states = [a.as_dict() for a in attachments]
    waiting = [a for a in attachments if a.state != "indexed"]
    if waiting:
        return {"status": PENDING, "attachments": states}
    from pheasant.services import retrieval

    cited_ids = {str(item) for item in (cited or [])}
    wanted = {a.receipt_id: a for a in attachments if a.receipt_id in cited_ids}
    found = retrieval.search(
        context,
        retrieval.SearchRequest(
            query=request.question,
            knowledge_base=request.knowledge_base,
            max_results=20,
            source_names=sorted({a.source_name for a in attachments}),
            principal=request.principal,
            principal_groups=request.principal_groups,
        ),
    )
    seen: set[Any] = set()
    for hit in found.get("results") or []:
        # A text hit names its file by node id; a graph hit by source and path.
        seen.add(str(hit.get("node_id") or ""))
        seen.add(str(hit.get("artifact_id") or ""))
        source = hit.get("source_id") or hit.get("source_name")
        seen.add((str(source or ""), str(hit.get("relative_path") or "")))
    missing = [
        a.receipt_id
        for a in wanted.values()
        if (a.source_name, a.relative_path) not in seen and a.artifact_id not in seen
    ]
    if not missing:
        return {"status": CONFIRMED, "attachments": states}
    payload = ask(request)
    return {"status": UPDATED, "attachments": states, "missing": missing, "answer": payload}
