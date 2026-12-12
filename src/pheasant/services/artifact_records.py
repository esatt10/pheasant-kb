"""Typed artifact record operations shared by HTTP and MCP."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from pheasant.artifacts.reinforcement import StateReinforcementIndex
from pheasant.artifacts.store import ArtifactRecordStore, artifact_source
from pheasant.config.schema import PheasantConfig
from pheasant.registry.source_registry import SourceRegistry
from pheasant.security.authorization import require_permission
from pheasant.security.identity import effective_principal
from pheasant.services import ServiceContext
from pheasant.services.errors import ArtifactNotFound, InvalidRequest

#: The record source ``record_artifact`` creates on its first write when the
#: region has none, under ``/state``. It replaces the ``agent-memory`` source
#: (``/memory``) that regions were configured with before; a region that
#: still has one keeps writing there (``artifact_source`` finds it first).
RECORDS_SOURCE = "artifact-records"
#: Outbox operations for a record the indexer writes on a serving replica's
#: behalf (``sync.artifact_projection``).
RECORD_WRITE = "record"
RECORD_ARCHIVE = "record_archive"


def source(context: ServiceContext, *, create: bool = False) -> Any:
    found = artifact_source(context.config, context.state)
    if found is not None or not create:
        return found
    config = context.config
    directory = Path(config.pheasant.state_path) / RECORDS_SOURCE
    found = PheasantConfig.model_validate(
        {
            "sources": [
                {
                    "name": RECORDS_SOURCE,
                    "type": "artifact",
                    "path": str(directory),
                    "include": ["**/*.md"],
                    "exclude": ["**/*.archived"],
                    "taxonomy": {"enabled": config.artifacts.taxonomy_enabled},
                    "sync": {"on_startup": False},
                }
            ]
        }
    ).sources[0]
    if not indexer_writes(context, found):
        directory.mkdir(parents=True, exist_ok=True)
    SourceRegistry(config, context.state).register_source(found)
    config.sources.append(found)
    return found


def indexer_writes(context: ServiceContext, found: Any) -> bool:
    """True when this process must hand ``found``'s files to the indexer.

    A process that does not index (an api replica) mounts ``/state``
    read-only, because the indexer is its only writer. Records kept there are
    therefore written by the indexer, from the artifact outbox, exactly as
    saved artifacts are; a record directory outside ``/state`` (a region's
    existing ``agent-memory`` at ``/memory``) is written in place as before.
    """

    from pheasant.services.artifact_dispatch import _deferred

    if not _deferred(context):
        return False
    try:
        Path(found.path).resolve().relative_to(Path(context.config.pheasant.state_path).resolve())
    except ValueError:
        return False
    return True


def _hand_to_indexer(
    context: ServiceContext, found: Any, operation: str, path: Path, content: str = ""
) -> None:
    from pheasant.persistence import artifact_outbox

    relative = path.relative_to(Path(found.path)).as_posix()
    with context.state.conn:
        artifact_outbox.enqueue(
            context.state,
            context.config.knowledge_base_id,
            # One intent per record file; a repeat coalesces into it.
            f"{operation}:{found.name}:{relative}",
            operation,
            {"source": found.name, "path": relative, "content": content},
        )


def visible(record: Any, principal: str | None) -> bool:
    return (
        record.scope == "org"
        or not record.written_by
        or record.written_by == effective_principal(principal)
    )


@dataclass(frozen=True)
class WriteRequest:
    text: str
    scope: str = "user"
    subject: str | None = None
    supersedes: str | None = None
    tags: tuple[str, ...] | list[str] = ()
    sync: bool = True
    kind: str = "fact"
    principal: str | None = None
    valid_until: str | None = None
    channel: str = "api"


def write(context: ServiceContext, request: WriteRequest) -> dict[str, Any]:
    require_permission("artifacts.manage")
    found = source(context, create=True)
    if found is None:
        raise InvalidRequest(
            "no artifact record source could be created; check that /state is writable"
        )
    who = effective_principal(request.principal) or None
    store = ArtifactRecordStore(found.path)
    deferred = indexer_writes(context, found)
    if request.supersedes:
        previous = next(
            (r for r in store.list_records() if r.record_id == request.supersedes), None
        )
        if previous is None or not visible(previous, who):
            raise InvalidRequest(
                "the replaced artifact is unknown or not visible to this principal"
            )
        if previous.scope != request.scope or previous.written_by != who:
            raise InvalidRequest("a replacement must retain its artifact's scope and writer")
    try:
        record, created = store.append(
            request.text,
            scope=request.scope,
            subject=request.subject,
            supersedes=request.supersedes,
            tags=request.tags,
            kind=request.kind,
            written_by=who,
            valid_until=request.valid_until,
            reinforcement=StateReinforcementIndex(context.state)
            if context.config.memory.reinforcement_enabled
            else None,
            writer=(
                lambda path, content: _hand_to_indexer(context, found, RECORD_WRITE, path, content)
            )
            if deferred
            else None,
        )
    except ValueError as exc:
        raise InvalidRequest(str(exc)) from exc
    from pheasant.telemetry import metrics

    outcome = store.last_outcome or ("created" if created else "duplicate")
    from pheasant.artifacts.publications import keep_version, publish, status

    content = {k: v for k, v in record.as_dict().items() if k != "path"}
    publication = status(context.state, context.config.knowledge_base_id, record.record_id)
    if record.scope != "session" and (created or publication is None):
        replaced = (
            request.supersedes
            if request.supersedes
            and status(context.state, context.config.knowledge_base_id, request.supersedes)
            else None
        )
        publish(
            context.state,
            context.config.knowledge_base_id,
            record.record_id,
            content,
            receipt={"source": found.name, "outcome": outcome},
            replaces=replaced,
        )
    else:
        with context.state.conn:
            keep_version(context.state, context.config.knowledge_base_id, record.record_id, content)
    metrics.record_memory_write(outcome, store.last_fold)
    payload = {
        "record": record.as_dict(),
        "artifact_id": record.record_id,
        "created": created,
        "source": found.name,
        "outcome": outcome,
    }
    if not created and request.text.strip() != record.text:
        payload["submitted_text"] = request.text.strip()
    if deferred and created:
        # The indexer writes the file and syncs its source; a request never
        # waits for it (the record is returned above, its index_status pending).
        from pheasant.services.artifact_dispatch import _wake_projection

        payload["sync"] = {"status": "queued", "via": "artifact_outbox"}
        _wake_projection(context)
    elif request.sync and created:
        try:
            if context.engine is not None and (context.indexing is None or context.indexing.local):
                payload["sync"] = context.engine.sync_source(
                    found.name, "incremental", enrich="deferred"
                ).__dict__
            elif context.indexing is not None:
                payload["sync"] = context.indexing.start_sync(found.name)
        except Exception as exc:
            payload["sync_deferred"] = str(exc)
    context.state.append_source_audit_event(
        uuid4().hex,
        found.name,
        "artifact_record_write",
        who or request.channel,
        request.channel,
        None,
        datetime.now(UTC).isoformat(),
        {
            "record_id": record.record_id,
            "scope": record.scope,
            "kind": record.kind,
            "created": created,
        },
    )
    return payload


def list_records(
    context: ServiceContext,
    principal: str | None = None,
    *,
    scope: str | None = None,
    current_only: bool = True,
) -> dict[str, Any]:
    found = source(context)
    if found is None:
        return {"records": [], "source": None}
    try:
        records = ArtifactRecordStore(found.path).list_records(scope, current_only=current_only)
    except ValueError as exc:
        raise InvalidRequest(str(exc)) from exc
    return {
        "records": [r.as_dict() for r in records if visible(r, principal)],
        "source": found.name,
    }


def get_record(
    context: ServiceContext, artifact_id: str, principal: str | None = None, *, record: Any = None
) -> dict:
    found = source(context)
    if found is None:
        raise ArtifactNotFound(artifact_id)
    if record is None:
        record = next(
            (
                r
                for r in ArtifactRecordStore(found.path).list_records()
                if r.record_id == artifact_id
            ),
            None,
        )
    if record is None or not visible(record, principal):
        raise ArtifactNotFound(artifact_id)
    from pheasant.artifacts.projection import artifact_id_for

    path = f"{record.scope}/{record.record_id}.md"
    return {
        "id": record.record_id,
        "kind": "report",
        "title": record.subject or record.text[:90],
        "created_at": record.asserted_at,
        "owner": record.written_by,
        "source": found.name,
        "folder": record.scope,
        "files": [],
        "has_visual": False,
        "semantic_type": record.kind,
        "node_id": artifact_id_for(found.name, record),
        "payload": {
            "answer": record.text,
            "files": [],
            "citations": [],
            "record": record.as_dict(),
            "source_path": path,
        },
        "index_status": "indexed"
        if context.state.rows(
            "SELECT id FROM artifacts WHERE source_id=? AND relative_path=?", (found.name, path)
        )
        else "pending",
    }


def retire(context: ServiceContext, artifact_id: str, principal: str | None = None) -> dict:
    require_permission("artifacts.manage")
    found = source(context)
    held = get_record(context, artifact_id, principal)
    store = ArtifactRecordStore(found.path)
    record = store.load(Path(held["payload"]["record"]["path"]))
    if indexer_writes(context, found):
        # The archived_documents row below keeps it out of every sync at
        # once; the indexer renames the file out of the include glob.
        _hand_to_indexer(context, found, RECORD_ARCHIVE, record.path)
    else:
        store.archive(record)
    import json

    from pheasant.artifacts.publications import deprecate
    from pheasant.persistence import archive
    from pheasant.security.acl import normalize_acl

    now = datetime.now(UTC).isoformat()
    acl = normalize_acl("artifact", record.as_dict())
    with context.state.conn:
        archive.add(
            context.state,
            source_id=found.name,
            relative_path=held["payload"]["source_path"],
            artifact_id=held["node_id"],
            kind="removed",
            now=now,
            archived_by=effective_principal(principal),
            acl=json.dumps(acl) if acl is not None else None,
        )
        context.state.conn.execute(
            "UPDATE memory_records SET valid_until=CASE "
            "WHEN valid_until IS NULL OR valid_until>? THEN ? ELSE valid_until END "
            "WHERE record_id=? AND source_id=?",
            (now, now, artifact_id, found.name),
        )
        deprecate(context.state, context.config.knowledge_base_id, artifact_id)
        from pheasant.services import watch_notices

        watch_notices.notify_removal(
            context,
            [artifact_id],
            "record_superseded",
            effective_principal(principal),
            records={artifact_id: {"kind": held.get("kind"), "title": held.get("title")}},
        )
    if context.engine is not None and (context.indexing is None or context.indexing.local):
        context.engine.sync_source(found.name, "incremental")
    elif context.indexing is not None:
        _queue_retirement(context, found.name)
    return {
        "deleted": artifact_id,
        "title": held["title"],
        "removed_files": [held["payload"]["source_path"]],
    }


def _queue_retirement(context: ServiceContext, source_name: str) -> None:
    from pheasant.sync.queue import IndexTask, queue_from_config

    queue = queue_from_config(context.config, context.state)
    if queue is None:
        remove = context.indexing.remove_documents or context.indexing.start_sync
        remove(source_name)
        return
    try:
        # Each newly retired path is work even within the broker's duplicate
        # window for an earlier sync of this same source configuration.
        queue.publish(
            IndexTask(
                id=f"artifact-retirement-{uuid4().hex}",
                source_id=source_name,
                payload={"operation": "prune_documents"},
            )
        )
    finally:
        queue.close()
