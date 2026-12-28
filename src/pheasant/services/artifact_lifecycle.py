from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import Any

from pheasant.services import ServiceContext
from pheasant.services import artifacts as store
from pheasant.services.errors import InvalidRequest

MAX_IDS = 5_000
BATCH = 500
RETENTION_PER_BEAT = 200


@dataclass(frozen=True)
class Selection:
    ids: list[str] | None = None
    owner: str | None = None
    conversation_id: str | None = None
    kind: str | None = None
    before: str | None = None
    archived: bool | None = None
    seen: dict[str, str] | None = None


def version_of(record: dict[str, Any]) -> str:
    said = json.dumps(
        [record.get("kind"), record.get("title"), record.get("payload")],
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(said.encode()).hexdigest()[:20]


def select(
    context: ServiceContext,
    selection: Selection,
    *,
    unpublished_only: bool = False,
    most: int | None = None,
) -> list[dict[str, Any]]:
    ids = list(dict.fromkeys(selection.ids or selection.seen or ()))
    if len(ids) > BATCH:
        if len(ids) > MAX_IDS:
            raise InvalidRequest(f"at most {MAX_IDS} artifacts per call; split the ids")
        return [
            record
            for start in range(0, len(ids), BATCH)
            for record in select(
                context,
                replace(selection, ids=ids[start : start + BATCH], seen=None),
                unpublished_only=unpublished_only,
            )
        ]
    selection = replace(selection, ids=ids or None)
    if not (
        selection.ids
        or selection.owner
        or selection.conversation_id
        or selection.kind
        or selection.before
    ):
        raise InvalidRequest(
            "name the artifacts: ids, or at least one of owner, conversation_id, kind, before"
        )
    clauses, params = ["kb_id=?"], [context.knowledge_base()]
    if unpublished_only:
        clauses.append(
            "NOT EXISTS (SELECT 1 FROM artifact_publications p WHERE "
            "p.kb_id=saved_artifacts.kb_id AND p.artifact_id=saved_artifacts.id "
            "AND p.status='published')"
        )
    if selection.ids:
        if any(
            str(i).startswith(("mem-", "evaluation:", "tuning:", "baseline:"))
            for i in selection.ids
        ):
            raise InvalidRequest("manage typed records and retrieval outputs individually")
        clauses.append(f"id IN ({','.join('?' for _ in selection.ids)})")
        params += [str(i) for i in selection.ids]
    for column, value in (
        ("owner", selection.owner),
        ("session_id", selection.conversation_id),
        ("kind", selection.kind),
    ):
        if value:
            clauses.append(f"{column}=?")
            params.append(value)
    if selection.before:
        clauses.append("created_at < ?")
        params.append(str(selection.before))
    if selection.archived is not None:
        clauses.append("archived_at IS NOT NULL" if selection.archived else "archived_at IS NULL")
    rows = context.state.rows(
        f"SELECT {store.COLUMNS} FROM saved_artifacts WHERE {' AND '.join(clauses)} "
        "ORDER BY created_at, id LIMIT ?",
        (*params, most),
    )
    return [store._record(row) for row in rows]


def delete_many(
    context: ServiceContext,
    selection: Selection,
    *,
    principal: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    chosen = select(context, selection)
    for record in chosen:
        store._load(context, record["id"], principal)
    seen = selection.seen
    changed = [
        record["id"]
        for record in chosen
        if seen is not None and seen.get(record["id"]) != version_of(record)
    ]
    versions = {record["id"]: version_of(record) for record in chosen}
    chosen = [record for record in chosen if record["id"] not in set(changed)]
    summaries = [store.summary_of(record) for record in chosen]
    from pheasant.services import watch_notices, watches

    ids = [record["id"] for record in chosen]
    actor = store.owner(principal) or watches.ANONYMOUS
    watching = watches.watcher_count(context, ids, excluding=actor)
    if dry_run:
        return {
            "dry_run": True,
            "matched": len(chosen),
            "artifacts": summaries,
            "watchers": watching,
            "versions": versions,
        }
    with watch_notices.removing("deleted_bulk", actor, batch=True):
        deleted = [store.delete(context, record["id"], principal)["deleted"] for record in chosen]
    return {
        "dry_run": False,
        "matched": len(chosen),
        "deleted": deleted,
        "watchers": watching,
        "changed": changed,
    }


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def archive(
    context: ServiceContext,
    selection: Selection,
    *,
    principal: str | None = None,
    _system: bool = False,
) -> dict[str, Any]:
    chosen = select(context, Selection(**{**selection.__dict__, "archived": False}))
    now = _now()
    for record in chosen:
        if not _system:
            store._load(context, record["id"], principal)
        from pheasant.artifacts.publications import deprecate
        from pheasant.services import watch_notices, watches

        with context.state.conn:
            context.state.conn.execute(
                "UPDATE saved_artifacts SET archived_at=?, updated_at=? WHERE id=? AND kb_id=?",
                (now, now, record["id"], context.knowledge_base()),
            )
            watch_notices.notify_removal(
                context,
                [record["id"]],
                "archived_retention" if _system else "archived",
                None if _system else (store.owner(principal) or watches.ANONYMOUS),
            )
        deprecate(context.state, context.knowledge_base(), record["id"])
        folder = (record.get("payload") or {}).get("folder")
        names = store.file_names(record)
        if folder and names:
            store._remove(context, folder, names, store.owner(principal))
    return {"archived": [r["id"] for r in chosen], "archived_at": now}


def restore(
    context: ServiceContext, selection: Selection, *, principal: str | None = None
) -> dict[str, Any]:
    chosen = select(context, Selection(**{**selection.__dict__, "archived": True}))
    restored, waiting = [], []
    for record in chosen:
        store._load(context, record["id"], principal)
        from pheasant.artifacts import publications

        publication = publications.status(context.state, context.knowledge_base(), record["id"])
        if publication and publication["status"] == "superseded":
            raise InvalidRequest(
                "publish a new replacement instead of restoring superseded content"
            )
        folder = (record.get("payload") or {}).get("folder") or ""
        pending = context.state.rows(
            "SELECT 1 AS x FROM archived_documents WHERE source_id=? AND relative_path LIKE ? "
            "LIMIT 1",
            (store.source_of(context), f"{folder}/%"),
        )
        if pending:
            waiting.append(record["id"])
            continue
        context.state.execute(
            "UPDATE saved_artifacts SET archived_at=NULL, updated_at=? WHERE id=? AND kb_id=?",
            (_now(), record["id"], context.knowledge_base()),
        )
        record["archived_at"] = None
        store._publish(context, record)
        if publication and publication["status"] == "deprecated":
            content = publications.version(
                context.state,
                context.knowledge_base(),
                record["id"],
                publication["revision_id"],
            )
            publications.publish(context.state, context.knowledge_base(), record["id"], content)
        restored.append(record["id"])
    if restored:
        from pheasant.services import watch_notices, watches

        actor = store.owner(principal) or watches.ANONYMOUS
        watch_notices.notify_restored(context, restored, actor)
    result: dict[str, Any] = {"restored": restored}
    if waiting:
        result["waiting"] = waiting
        result["note"] = (
            "still being taken out of the index; restore these after the next artifacts sync"
        )
    return result


def run_retention(context: ServiceContext, *, now: datetime | None = None) -> dict[str, Any]:
    from pheasant.services import kb_scope

    result = _retain(context, now=now)
    others: dict[str, Any] = {}
    for row in context.state.rows(
        "SELECT kb_id FROM knowledge_base_lifecycle WHERE status='active' ORDER BY kb_id"
    ):
        with kb_scope.bound_owner(context.state, str(row["kb_id"])):
            others[str(row["kb_id"])] = _retain(context, now=now)
    return {**result, "knowledge_bases": others} if others else result


def _retain(context: ServiceContext, *, now: datetime | None = None) -> dict[str, Any]:
    from pheasant.services import artifact_settings

    settings = artifact_settings.current(context)
    if not settings.retention_days:
        return {"archived": 0, "enabled": False}
    cutoff = ((now or datetime.now(UTC)) - timedelta(days=settings.retention_days)).isoformat(
        timespec="seconds"
    )
    kinds = list(settings.retention_kinds or []) or [None]
    archived: list[str] = []
    for kind in kinds:
        chosen = select(
            context,
            Selection(kind=kind, before=cutoff, archived=False),
            unpublished_only=True,
            most=BATCH,
        )
        protected = {
            str(r["artifact_id"])
            for r in context.state.rows(
                "SELECT artifact_id FROM artifact_publications "
                "WHERE kb_id=? AND status='published'",
                (context.knowledge_base(),),
            )
        }
        ids = [r["id"] for r in chosen if r["id"] not in protected][
            : RETENTION_PER_BEAT - len(archived)
        ]
        if ids:
            archived += archive(context, Selection(ids=ids), principal="retention", _system=True)[
                "archived"
            ]
        if len(archived) >= RETENTION_PER_BEAT:
            break
    return {"archived": len(archived), "enabled": True, "cutoff": cutoff}


def file_legacy(context: ServiceContext, records: list[dict[str, Any]]) -> None:
    _name_unnamed(context, records)
    _renumber_threads(context, records)
    _file_unfiled(context, records)


FILE_PER_LISTING = 20


def _renumber_threads(context: ServiceContext, records: list[dict[str, Any]]) -> None:
    from pheasant.services.artifact_trace import THREAD_NUMBERING, renumbered

    for record in records:
        payload = record.get("payload") or {}
        if record.get("kind") != "thread" or payload.get("citation_numbering") == THREAD_NUMBERING:
            continue
        record["payload"] = renumbered(payload)
        store._save_payload(context, record["id"], record["payload"])
        if record["payload"].get("folder"):
            store._publish(context, record)


def _file_unfiled(context: ServiceContext, records: list[dict[str, Any]]) -> None:
    stale = [
        r
        for r in records
        if not r.get("archived_at")
        and not store._current_grammar((r.get("payload") or {}).get("folder"))
    ]
    for record in stale[:FILE_PER_LISTING]:
        payload = record["payload"]
        old = payload.get("folder")
        names = store.file_names(record)
        payload["folder"] = store.folder_for(
            record.get("owner"),
            record["created_at"],
            record["title"],
            record["id"],
            record.get("conversation_id"),
        )
        store._save_payload(context, record["id"], payload)
        store._publish(context, record)
        if old and names:
            store._remove(context, old, names, record.get("owner"))


def _name_unnamed(context: ServiceContext, records: list[dict[str, Any]]) -> None:
    from pheasant.assistant.artifact_files import extension_for

    for record in records:
        payload = record.get("payload") or {}
        renamed: list[str] = []
        for file in payload.get("files") or []:
            name = str(file.get("name") or "")
            extension = extension_for(file.get("language"))
            if extension and name and not PurePosixPath(name).suffix:
                renamed.append(name)
                file["name"] = name + extension
        if not renamed:
            continue
        store._save_payload(context, record["id"], payload)
        if payload.get("folder"):
            store._publish(context, record)
            store._remove(context, payload["folder"], renamed, record.get("owner"))
