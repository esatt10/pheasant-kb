from __future__ import annotations

import base64
import binascii
import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pheasant.ingestion.landing_service import LandingServiceError
from pheasant.persistence import receipts as receipt_ledger
from pheasant.security import corpus_policy
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, visibility
from pheasant.services.errors import (
    ContaminationRefused,
    ContentGuardBlocked,
    InvalidRequest,
    LandingServiceUnavailable,
    LandingZoneUnwritable,
)
from pheasant.services.size_guard import require_room

DISPOSITIONS = ("accepted", "indexed", "rejected", "failed")


def _now() -> str:
    return datetime.now(tz=UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class SubmissionItem:
    relative_path: str
    content: bytes
    idempotency_key: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def key(self) -> str:
        if self.idempotency_key:
            return self.idempotency_key
        digest = hashlib.sha256()
        digest.update(self.relative_path.encode("utf-8"))
        digest.update(b"\x1f")
        digest.update(self.content)
        return f"sha256:{digest.hexdigest()}"

    def sha256(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


@dataclass(frozen=True)
class SubmissionRequest:
    items: list[SubmissionItem]
    source_name: str = "submissions"
    knowledge_base: str | None = None
    submission_id: str | None = None
    agent_id: str | None = None


def decode_submission_content(text: str, content_encoding: str = "utf-8") -> bytes:
    if content_encoding == "utf-8":
        return text.encode("utf-8")
    if content_encoding != "base64":
        raise InvalidRequest("content_encoding must be utf-8 or base64")
    try:
        return base64.b64decode(text, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise InvalidRequest("Invalid base64 document content") from exc


def _blocking_scanner(context: ServiceContext, kb_id: str) -> Any:
    from pheasant.security import content_guard

    try:
        from pheasant.persistence import guard_tables
        from pheasant.services.content_guard import policy_for

        policy = policy_for(context, kb_id)
        if not policy.enabled or not any(
            policy.action(c) == "block" for c in content_guard.CATEGORIES
        ):
            return None
        return content_guard.Scanner(policy, salt=guard_tables.salt(context.state))
    except Exception:  # noqa: BLE001 - a store without the tables: the sync still applies it
        return None


def _check_guard(scanner: Any, relative: str, content: bytes) -> None:
    if b"\x00" in content[:4096]:
        return
    text = content.decode("utf-8", errors="ignore")
    outcome, findings = scanner.check_text(text)
    if outcome == "block":
        blocked = [f.detector for f in findings if f.action == "block"]
        raise ContentGuardBlocked(relative, blocked)


def check_content_guard(context: ServiceContext, kb_id: str, relative: str, content: bytes) -> None:
    scanner = _blocking_scanner(context, kb_id)
    if scanner is not None:
        _check_guard(scanner, relative, content)


def submit(context: ServiceContext, request: SubmissionRequest) -> dict[str, Any]:
    _require_submitter(context, request)
    if not request.items:
        raise InvalidRequest("A submission needs at least one item")
    kb_id = resolve_write_kb(context, request.knowledge_base, request.source_name)
    submission_id = request.submission_id or f"sub-{uuid.uuid4().hex[:16]}"
    source_name = scoped_landing_name(context, kb_id, request.source_name, fallback="submissions")
    zone = context.landing_zone()
    directory = _submission_root(zone, source_name)
    require_landing_source(context.config, context.state, source_name, directory)
    denylist = _denylist(context.config)
    limits = getattr(getattr(context.config, "sync", None), "limits", None)
    max_bytes = (getattr(limits, "max_file_size_mb", 0) or 0) * 1024 * 1024 or None
    submitter = _submitter()
    blocker = _blocking_scanner(context, kb_id)

    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for item in request.items:
        key = item.key()
        existing = receipt_ledger.get(context.state, kb_id, key)
        try:
            relative = _placement(item.relative_path, existing)
            check_denylist(relative, denylist)
            _check_size(relative, item.content, max_bytes)
            if blocker is not None:
                _check_guard(blocker, relative, item.content)
        except InvalidRequest as exc:
            receipt = receipt_ledger.record(
                context.state,
                kb_id=kb_id,
                idempotency_key=key,
                submission_id=submission_id,
                source_name=source_name,
                now=_now(),
                disposition="rejected",
                content_sha256=item.sha256(),
                error_code=exc.code,
                retryable=exc.retryable,
                detail={
                    "reason": str(exc),
                    "agent_id": request.agent_id,
                    **item.metadata,
                    "submitted_by": submitter,
                },
            )
            rejected.append(receipt)
            continue
        try:
            placement = zone.write(source_name, relative, item.content, unique=False)
        except LandingServiceError as exc:
            raise LandingServiceUnavailable(exc) from exc
        except OSError as exc:
            raise LandingZoneUnwritable(directory, exc) from exc
        target = placement.stored.path
        receipt = receipt_ledger.record(
            context.state,
            kb_id=kb_id,
            idempotency_key=key,
            submission_id=submission_id,
            source_name=source_name,
            now=_now(),
            disposition="accepted",
            artifact_id=_artifact_id(source_name, relative),
            content_sha256=item.sha256(),
            detail={
                "relative_path": relative,
                "path": target,
                "agent_id": request.agent_id,
                **item.metadata,
                "submitted_by": submitter,
            },
        )
        accepted.append(receipt)

    if accepted:
        register_landing_source(
            context.config,
            context.state,
            source_name,
            directory,
            description=f"Documents submitted through submit_documents ({source_name})",
        )

    return {
        "knowledge_base": kb_id,
        "submission_id": submission_id,
        "source_name": source_name,
        "directory": str(directory),
        "submitted": len(request.items),
        "accepted": [_public(receipt) for receipt in accepted],
        "rejected": [_public(receipt) for receipt in rejected],
        "indexed": 0,
        "next": "sync the source, then call ingest_acknowledge to cross the index barrier",
        "visibility": visibility.issue(context.state, source_name) if accepted else None,
    }


def acknowledge_indexed(
    context: ServiceContext,
    knowledge_base: str | None,
    submission_id: str | None = None,
) -> dict[str, Any]:
    require_permission("sources.manage")

    kb_id = context.knowledge_base(knowledge_base)
    pending = receipt_ledger.listing(
        context.state, kb_id, submission_id=submission_id, disposition="accepted", limit=10_000
    )
    crossed = 0
    for receipt in pending:
        artifact_id = receipt.get("artifact_id")
        if not artifact_id:
            continue
        rows = context.state.rows(
            "SELECT a.id AS id, a.sha256 AS sha256,"
            " (SELECT COUNT(*) FROM chunks c WHERE c.artifact_id = a.id) AS chunks"
            " FROM artifacts a WHERE a.id=?",
            (artifact_id,),
        )
        if not rows:
            continue
        receipt_ledger.record(
            context.state,
            kb_id=kb_id,
            idempotency_key=str(receipt["idempotency_key"]),
            submission_id=str(receipt["submission_id"]),
            source_name=receipt.get("source_name"),
            now=_now(),
            disposition="indexed",
            indexed_at=_now(),
            artifact_id=artifact_id,
            chunk_count=int(rows[0]["chunks"] or 0),
            detail=dict(receipt.get("detail") or {}),
            counts_as_submission=False,
        )
        crossed += 1
    return {
        "knowledge_base": kb_id,
        "submission_id": submission_id,
        "acknowledged": crossed,
        "still_accepted": len(pending) - crossed,
    }


def ingest_status(
    context: ServiceContext,
    knowledge_base: str | None,
    *,
    idempotency_key: str | None = None,
    submission_id: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    kb_id = context.knowledge_base(knowledge_base)
    if idempotency_key:
        receipt = receipt_ledger.get(context.state, kb_id, idempotency_key)
        return {
            "knowledge_base": kb_id,
            "receipts": [_public(receipt)] if receipt else [],
            "found": receipt is not None,
        }
    receipts = receipt_ledger.listing(
        context.state, kb_id, submission_id=submission_id, limit=limit
    )
    return {
        "knowledge_base": kb_id,
        "submission_id": submission_id,
        "receipts": [_public(receipt) for receipt in receipts],
        "found": bool(receipts),
    }


def reconcile(
    context: ServiceContext,
    knowledge_base: str | None,
    submission_id: str | None = None,
) -> dict[str, Any]:
    kb_id = context.knowledge_base(knowledge_base)
    report = receipt_ledger.reconcile(context.state, kb_id, submission_id=submission_id)
    report["silent_loss"] = report["unaccounted"]
    report["duplicated"] = len(report["duplicated_artifacts"])
    report["reconciled"] = report["silent_loss"] == 0 and report["duplicated"] == 0
    return report


def _artifact_id(source_name: str, relative: str) -> str:
    return f"file:{source_name}:{relative}:branch=none"


def _require_submitter(context: ServiceContext, request: SubmissionRequest | None) -> None:
    from pheasant.security.authorization import allowed
    from pheasant.services import default_kb, private_visibility

    if allowed("sources.manage"):
        return
    target = None
    if request is not None:
        target = request.knowledge_base or default_kb.for_writes(context)
    if not target or not private_visibility.owns_private_kb(context, target):
        require_permission("sources.manage")


def resolve_write_kb(
    context: ServiceContext, requested: str | None, source: str | None = None
) -> str:
    from pheasant.security.authorization import allowed
    from pheasant.services import default_kb, kb_scope, knowledge_bases, private_visibility

    if not requested and not kb_scope.requested():
        requested = default_kb.for_writes(context)
    kb_id = context.knowledge_base(requested)
    if not allowed("sources.manage") and not private_visibility.owns_private_kb(context, kb_id):
        require_permission("sources.manage")
    bound = kb_scope.requested()
    if bound and context.knowledge_base(bound) != kb_id:
        raise InvalidRequest("knowledge base differs from the request scope")
    knowledge_bases.require_writable(context, kb_id, source)
    require_room(context, kb_id)
    return kb_id


def scoped_landing_name(context: ServiceContext, kb_id: str, raw: str, *, fallback: str) -> str:
    from pheasant.ingestion.landing import safe_filename
    from pheasant.services import kb_scope

    name = safe_filename(raw or fallback, fallback=fallback)
    configured = context.config.knowledge_base_id
    owner = kb_scope.owner_of(name, configured)
    if owner != configured and owner != kb_id:
        raise InvalidRequest("source belongs to a different knowledge base")
    qualified = kb_scope.qualify(kb_id, name, configured)
    if safe_filename(qualified, fallback=fallback) != qualified:
        raise InvalidRequest("qualified source name is too long")
    return qualified


def require_landing_source(config: Any, state: Any, name: str, directory: Any) -> None:
    from pathlib import Path

    row = state.get_source(name)
    held = next((source for source in config.sources if source.name == name), None)
    if row:
        kind, path = str(row.get("type") or ""), str(row.get("path") or "")
        enabled = bool(row.get("enabled"))
    elif held:
        kind = str(getattr(held.type, "value", held.type))
        path = str(held.path)
        enabled = bool(held.enabled)
    else:
        return
    if (
        (not enabled and not state.source_removed(name))
        or kind != "document_folder"
        or Path(path).resolve() != Path(directory).resolve()
    ):
        raise InvalidRequest("source name is already in use by another or disabled source")


def _submission_root(zone: Any, source_name: str) -> str:
    try:
        return zone.directory(source_name)
    except LandingServiceError as exc:
        raise LandingServiceUnavailable(exc) from exc
    except OSError as exc:
        raise LandingZoneUnwritable(source_name, exc) from exc


def _placement(raw: str, existing: dict[str, Any] | None) -> str:
    from pheasant.ingestion.landing import safe_filename

    if existing:
        recorded = str((existing.get("detail") or {}).get("relative_path") or "")
        if recorded:
            return recorded
    raw_parts = str(raw or "").replace("\\", "/").split("/")
    parts = [part for part in raw_parts if part not in ("", ".", "..")]
    if not parts:
        raise InvalidRequest("An item needs a relative_path")
    cleaned = [safe_filename(part, fallback="item") for part in parts]
    return "/".join(cleaned)


def _check_size(relative: str, content: bytes, max_bytes: int | None) -> None:
    if not content:
        raise InvalidRequest(f"{relative} is empty")
    if max_bytes is not None and len(content) > max_bytes:
        raise InvalidRequest(
            f"{relative} is {len(content) // (1024 * 1024)} MB, over the "
            f"{max_bytes // (1024 * 1024)} MB per-item limit (sync.limits.max_file_size_mb)"
        )


def _denylist(config: Any) -> tuple[str, ...]:
    return corpus_policy.denylist_of(config)


def check_denylist(relative: str, patterns: tuple[str, ...]) -> None:
    pattern = corpus_policy.denied_by(relative, patterns)
    if pattern:
        raise ContaminationRefused(relative, pattern)


def register_landing_source(
    config: Any,
    state: Any,
    name: str,
    directory: Any,
    *,
    description: str | None = None,
) -> Any:
    from pheasant.config.schema import PheasantConfig
    from pheasant.registry.source_registry import SourceRegistry

    require_landing_source(config, state, name, directory)
    if state.get_source(name) and not state.source_removed(name):
        SourceRegistry(config, state).adopt(name)
    existing = (
        None
        if state.source_removed(name)
        else next((s for s in config.sources if s.name == name), None)
    )
    if existing is not None:
        return existing
    source = PheasantConfig.model_validate(
        {
            "sources": [
                {
                    "name": name,
                    "type": "document_folder",
                    "path": str(directory),
                    "description": description or f"Documents uploaded through the UI ({name})",
                    "include": ["**/*"],
                }
            ]
        }
    ).sources[0]
    SourceRegistry(config, state).register_source(source)
    config.sources = [s for s in config.sources if s.name != name]
    config.sources.append(source)
    return source


def _submitter() -> str | None:
    from pheasant.security.identity import current_identity

    identity = current_identity()
    return identity.principal if identity is not None else None


def public_receipt(receipt: dict[str, Any] | None) -> dict[str, Any]:
    return _public(receipt)


def _public(receipt: dict[str, Any] | None) -> dict[str, Any]:
    if not receipt:
        return {}
    return {
        "receipt_id": receipt["receipt_id"],
        "idempotency_key": receipt["idempotency_key"],
        "submission_id": receipt["submission_id"],
        "source_name": receipt.get("source_name"),
        "disposition": receipt["disposition"],
        "submitted_at": receipt["submitted_at"],
        "updated_at": receipt["updated_at"],
        "indexed_at": receipt.get("indexed_at"),
        "artifact_id": receipt.get("artifact_id"),
        "content_sha256": receipt.get("content_sha256"),
        "chunk_count": receipt.get("chunk_count"),
        "submissions": receipt.get("submissions", 1),
        "error_code": receipt.get("error_code"),
        "retryable": bool(receipt.get("retryable")),
        "detail": receipt.get("detail") or {},
    }
