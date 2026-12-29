from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any

from pheasant.ingestion.landing import owned_upload_directory
from pheasant.persistence import archive
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, kb_scope
from pheasant.services.errors import (
    AmbiguousDocument,
    DocumentNotFound,
    InvalidRequest,
    NotReinstatable,
)

MAX_DOCUMENTS = 50


@dataclass(frozen=True)
class Indexing:
    local: bool
    start_sync: Callable[[str], dict[str, Any]]
    remove_documents: Callable[[str], dict[str, Any]] | None = None
    remove_source: Callable[[str], dict[str, Any]] | None = None


@dataclass(frozen=True)
class ArchiveRequest:
    documents: list[str] = field(default_factory=list)
    knowledge_base: str | None = None
    source_name: str | None = None
    principal: str | None = None
    principal_groups: list[str] | None = None
    actor: str | None = None
    folders: list[str] | None = None
    artifact_ids: tuple[str, ...] = ()
    approval: str | None = None


@dataclass(frozen=True)
class ArchivedRequest:
    knowledge_base: str | None = None
    source_name: str | None = None
    path_prefix: str | None = None
    limit: int = 200
    offset: int = 0
    principal: str | None = None
    principal_groups: list[str] | None = None


def archive_documents(context: ServiceContext, request: ArchiveRequest) -> dict[str, Any]:
    require_permission("sources.manage")

    kb_id = context.knowledge_base(request.knowledge_base)
    from pheasant.services import holding, knowledge_bases, scope

    knowledge_bases.require_writable(context, kb_id, request.source_name)
    names = [] if request.artifact_ids else _requested(request.documents, request.folders)

    chosen: dict[str, Any] = {
        key: row
        for key, row in {**_folder_rows(context, request), **_by_id(context, request)}.items()
        if kb_scope.owns(
            context.state, kb_id, str(row["source_id"]), context.config.knowledge_base_id
        )
    }
    for name in names:
        rows = scope.named(
            context,
            name,
            source_name=request.source_name,
            principal=request.principal,
            principal_groups=request.principal_groups,
        )
        rows = kb_scope.visible_rows(context, kb_id, rows, key="source_id")
        if not rows:
            raise DocumentNotFound(f"{name} (no document by that name to remove)")
        if len(rows) > 1:
            raise AmbiguousDocument(name, sorted(_qualified(r) for r in rows))
        chosen[str(rows[0]["id"])] = rows[0]
    now = _now()
    documents: list[dict[str, Any]] = []
    by_source: dict[str, list[str]] = {}
    for artifact_id, row in chosen.items():
        source_name = str(row["source_id"])
        kind = "removed" if _is_upload(context, source_name) else "archived"
        archive.add(
            context.state,
            source_id=source_name,
            relative_path=str(row["relative_path"]),
            artifact_id=artifact_id,
            kind=kind,
            now=now,
            archived_by=request.actor or request.principal,
            acl=_acl_of(context, artifact_id),
        )
        path = str(row["relative_path"])
        if kind == "removed" or request.approval:
            holding.keep(
                context,
                holding.DOCUMENT,
                f"{source_name}/{path}",
                path,
                kb_id=kb_id,
                data={
                    "source": source_name,
                    "path": path,
                    "upload": kind == "removed",
                    "artifact_id": artifact_id,
                },
                approval=request.approval,
                who=request.principal,
            )
        documents.append(_document(source_name, path, artifact_id, kind))
        by_source.setdefault(source_name, []).append(str(row["relative_path"]))
    sources = {name: _apply_removal(context, name) for name in sorted(by_source)}
    from pheasant.services import artifacts, watch_notices

    with watch_notices.removing(
        "folder_removed" if request.folders else "readme_removed",
        request.actor or request.principal,
    ):
        for name, paths in by_source.items():
            artifacts.forget_removed(context, name, paths)
    _audit(context, kb_id, "documents.archived", by_source)
    return {
        "knowledge_base": kb_id,
        "status": _overall(sources.values(), "removed"),
        "documents": documents[:MAX_LISTED],
        "documents_total": len(documents),
        "sources": sources,
    }


def reinstate_documents(context: ServiceContext, request: ArchiveRequest) -> dict[str, Any]:
    require_permission("sources.manage")

    kb_id = context.knowledge_base(request.knowledge_base)
    names = _requested(request.documents, request.folders)
    held = _readable(context, _held(context, request.source_name), request)
    held = kb_scope.visible_rows(context, kb_id, held, key="source_id")
    chosen: dict[tuple[str, str], dict[str, Any]] = {}
    for folder in _folder_names(request.folders):
        source_name, prefix = _split_folder(context, folder, request.source_name)
        inside = [
            row
            for row in held
            if row["source_id"] == source_name
            and (
                row["relative_path"] == prefix or str(row["relative_path"]).startswith(f"{prefix}/")
            )
            and row["kind"] != "removed"
        ]
        if not inside:
            raise DocumentNotFound(f"{folder} (nothing archived under that folder)")
        chosen.update({(str(r["source_id"]), str(r["relative_path"])): r for r in inside})
    for name in names:
        rows = [row for row in held if _names_row(row, name)]
        if not rows:
            raise DocumentNotFound(f"{name} (no archived document by that name)")
        if len(rows) > 1:
            raise AmbiguousDocument(name, sorted(_qualified(r) for r in rows))
        row = rows[0]
        if row["kind"] == "removed":
            raise NotReinstatable(_qualified(row))
        chosen[(str(row["source_id"]), str(row["relative_path"]))] = row
    by_source: dict[str, list[str]] = {}
    for source_name, path in chosen:
        by_source.setdefault(source_name, []).append(path)
    for source_name, paths in by_source.items():
        archive.remove(context.state, source_name, paths)
    sources = {name: _indexing(context).start_sync(name) for name in sorted(by_source)}
    _audit(context, kb_id, "documents.reinstated", by_source)
    return {
        "knowledge_base": kb_id,
        "status": _overall(sources.values(), "reinstated"),
        "documents": [
            _document(source, path, row.get("artifact_id"), "reinstated")
            for (source, path), row in chosen.items()
        ],
        "sources": sources,
    }


def archived_documents(context: ServiceContext, request: ArchivedRequest) -> dict[str, Any]:
    kb_id = context.knowledge_base(request.knowledge_base)
    rows = _readable(context, _held(context, request.source_name), request)
    rows = kb_scope.visible_rows(context, kb_id, rows, key="source_id")
    prefix = str(request.path_prefix or "").strip("/")
    if prefix:
        rows = [
            r
            for r in rows
            if r["relative_path"] == prefix or str(r["relative_path"]).startswith(f"{prefix}/")
        ]
    limit = max(1, min(int(request.limit or 200), 500))
    offset = max(0, int(request.offset or 0))
    page = rows[offset : offset + limit]
    return {
        "knowledge_base": kb_id,
        "source_name": request.source_name,
        "path_prefix": prefix or None,
        "documents": [
            {
                **_document(
                    str(r["source_id"]), str(r["relative_path"]), r.get("artifact_id"), r["kind"]
                ),
                "archived_at": r.get("archived_at"),
                "archived_by": r.get("archived_by"),
            }
            for r in page
        ],
        "total": len(rows),
        "page": {
            "offset": offset,
            "limit": limit,
            "returned": len(page),
            "has_more": offset + len(page) < len(rows),
        },
    }


def _apply_removal(context: ServiceContext, source_name: str) -> dict[str, Any]:
    indexing = _indexing(context)
    if not indexing.local:
        remove = indexing.remove_documents or indexing.start_sync
        return {**remove(source_name), "status": "removal_queued"}
    from pheasant.sync import archived as archived_step

    try:
        removed = archived_step.apply(context.engine, source_name)
    except RuntimeError as exc:
        return {"status": "removal_pending", "detail": str(exc)}
    return {"status": "removed", "removed_artifacts": removed}


def _indexing(context: ServiceContext) -> Indexing:
    if context.indexing is not None:
        return context.indexing

    def sync_here(source_name: str) -> dict[str, Any]:
        result = context.engine.sync_source(source_name, "incremental")
        return {
            "status": "synced",
            "indexed": result.indexed_artifacts,
            "result_status": result.status,
        }

    return Indexing(local=True, start_sync=sync_here)


MAX_FOLDER_DOCUMENTS = 5000
MAX_LISTED = 200


def _by_id(context: ServiceContext, request: ArchiveRequest) -> dict[str, Any]:
    if not request.artifact_ids:
        return {}
    rows = context.state.rows(
        "SELECT id, source_id, relative_path, acl FROM artifacts WHERE id = ANY(?)",
        (list(request.artifact_ids),),
    )
    return {str(row["id"]): row for row in _readable(context, list(rows), request)}


def _folder_names(raw: list[str] | str | None) -> list[str]:
    from pheasant.services import scope

    return scope.names(raw)


def _split_folder(context: ServiceContext, folder: str, source_name: str | None) -> tuple[str, str]:
    text = folder.strip().strip("/")
    if source_name:
        path = text[len(source_name) + 1 :] if text.startswith(f"{source_name}/") else text
        source = source_name
    else:
        source, _, path = text.partition("/")
        known = any(s.name == source for s in context.config.sources) or context.state.get_source(
            source
        )
        if not known:
            raise InvalidRequest(f"name the folder as <source>/<path>; {source!r} is not a source")
    path = path.strip("/")
    if not path or path == source:
        raise InvalidRequest(
            f"{source} is a whole source: remove the source instead (remove_source), "
            "or name a folder inside it"
        )
    return source, path


def _folder_rows(context: ServiceContext, request: ArchiveRequest) -> dict[str, Any]:
    from pheasant.services import scope

    chosen: dict[str, Any] = {}
    for folder in _folder_names(request.folders):
        source_name, prefix = _split_folder(context, folder, request.source_name)
        rows = scope.under(
            context,
            source_name,
            prefix,
            principal=request.principal,
            principal_groups=request.principal_groups,
        )
        if not rows:
            raise DocumentNotFound(f"{folder} (no documents under that folder)")
        chosen.update({str(row["id"]): row for row in rows})
        if len(chosen) > MAX_FOLDER_DOCUMENTS:
            raise InvalidRequest(
                f"these folders hold more than {MAX_FOLDER_DOCUMENTS} documents; remove them "
                "a folder at a time, or remove the source"
            )
    return chosen


def _requested(raw: list[str] | str | None, folders: list[str] | str | None = None) -> list[str]:
    from pheasant.services import scope

    names = scope.names(raw)
    if not names and not scope.names(folders):
        raise InvalidRequest(
            "name at least one document (id, source/path or path) or folder (source/path)"
        )
    if len(names) > MAX_DOCUMENTS:
        raise InvalidRequest(f"{len(names)} documents named; at most {MAX_DOCUMENTS} per call")
    return names


def _held(context: ServiceContext, source_name: str | None) -> list[dict[str, Any]]:
    if source_name:
        return archive.for_source(context.state, source_name)
    return archive.everything(context.state)


def _readable(context: ServiceContext, rows: list[dict[str, Any]], request: Any) -> list[dict]:
    from pheasant.services.inventory import reader

    admit = reader(context, request.principal, request.principal_groups)
    return list(admit(rows)) if admit is not None else rows


def _names_row(row: dict[str, Any], name: str) -> bool:
    if name.startswith("file:"):
        return row.get("artifact_id") == name
    wanted = name.lower().strip("/")
    relative = str(row["relative_path"]).lower()
    qualified = f"{str(row['source_id']).lower()}/{relative}"
    return wanted in {relative, qualified} or relative.endswith(f"/{wanted}")


def _is_upload(context: ServiceContext, source_name: str) -> bool:
    row = context.state.get_source(source_name)
    if not row:
        return False
    state_path = getattr(getattr(context.config, "pheasant", None), "state_path", None)
    if state_path is None:
        return False
    owned = owned_upload_directory(state_path, str(row["name"]), str(row["type"]), str(row["path"]))
    return owned is not None


def _acl_of(context: ServiceContext, artifact_id: str) -> str | None:
    rows = context.state.rows("SELECT acl FROM artifacts WHERE id=? LIMIT 1", (artifact_id,))
    value = rows[0]["acl"] if rows else None
    return value if isinstance(value, str) or value is None else json.dumps(value)


def _document(source: str, path: str, artifact_id: Any, disposition: str) -> dict[str, Any]:
    return {
        "source_name": source,
        "path": path,
        "name": PurePosixPath(path).name,
        "id": artifact_id,
        "disposition": disposition,
        "reinstatable": disposition == "archived",
    }


def _qualified(row: Any) -> str:
    return f"{row['source_id']}/{row['relative_path']}"


def _overall(results: Any, done: str) -> str:
    statuses = {str(result.get("status")) for result in results}
    if statuses <= {"removed", "synced", "syncing"}:
        return done
    return "queued" if statuses & {"removal_queued", "queued"} else "pending"


def _audit(context: ServiceContext, kb_id: str, action: str, by_source: dict) -> None:
    from pheasant.services import audit

    for source_name, paths in by_source.items():
        audit.record(
            context.state,
            action,
            "source",
            source_name,
            knowledge_base=kb_id,
            details={"documents": paths[:MAX_LISTED], "total": len(paths)},
        )


def _now() -> str:
    return datetime.now(tz=UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
