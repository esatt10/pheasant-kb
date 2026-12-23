from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from pheasant.ingestion.content_types import MEMORY_ARTIFACT_TYPE
from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest, SourceNotFound

MAX_DOCUMENTS = 500
MAX_EXTENSIONS = 12
ORDERS = ("path", "recent")

ARTIFACT_SCOPE = (
    "a.type <> ? AND substr(a.source_id, 1, 2) <> '__' "
    "AND NOT EXISTS (SELECT 1 FROM removed_sources r WHERE r.source_id = a.source_id)"
    " AND NOT EXISTS (SELECT 1 FROM archived_documents h WHERE h.source_id=a.source_id "
    "AND h.relative_path=a.relative_path)"
)


@dataclass(frozen=True)
class DocumentsRequest:
    knowledge_base: str | None = None
    source_name: str | None = None
    extensions: list[str] = field(default_factory=list)
    path_contains: str | None = None
    order: str = "path"
    limit: int = 50
    offset: int = 0
    principal: str | None = None
    principal_groups: list[str] | None = None
    path_prefix: str | None = None
    exclude_documents: list[str] | None = None
    as_of: str | None = None


def documents(context: ServiceContext, request: DocumentsRequest) -> dict[str, Any]:
    from pheasant.services import history

    with history.reading(context, request.as_of) as instant:
        listed = _documents(context, request, instant)
        if instant is not None:
            history.annotate(context, listed["documents"])
            listed["as_of"] = history.describe(context, instant)
    return listed


def _documents(
    context: ServiceContext, request: DocumentsRequest, instant: str | None
) -> dict[str, Any]:
    from pheasant.services import fluid_cut, history

    cut = fluid_cut.cut_for(context, request.knowledge_base)
    history.refuse_with(instant, a_composition=cut is not None)
    if cut is not None:
        return fluid_cut.documents(context, cut, request)
    kb_id = context.knowledge_base(request.knowledge_base)
    if request.order not in ORDERS:
        raise InvalidRequest(f"order must be one of {', '.join(ORDERS)}; got {request.order!r}")
    limit = max(1, min(int(request.limit), MAX_DOCUMENTS))
    offset = max(0, int(request.offset))
    if request.source_name and not context.state.get_source(request.source_name):
        raise SourceNotFound(request.source_name)
    from pheasant.services import kb_scope

    if request.source_name:
        kb_scope.require_source(context, kb_id, request.source_name)
    extensions = normalize_extensions(request.extensions)

    owned, owned_params = kb_scope.artifact_clause(context, kb_id)
    where = [ARTIFACT_SCOPE + owned]
    params: list[Any] = [MEMORY_ARTIFACT_TYPE, *owned_params]
    if request.source_name:
        where.append("a.source_id = ?")
        params.append(request.source_name)
    if extensions:
        where.append("(" + " OR ".join("LOWER(a.relative_path) LIKE ?" for _ in extensions) + ")")
        params.extend(f"%{extension}" for extension in extensions)
    scope = None
    if request.path_prefix or request.exclude_documents:
        from pheasant.search.criteria import path_scope_sql
        from pheasant.services import scope as scope_service

        scope = scope_service.resolve(
            context,
            source_name=request.source_name,
            path_prefix=request.path_prefix,
            exclude_documents=request.exclude_documents,
            principal=request.principal,
            principal_groups=request.principal_groups,
        )
        scoped, scoped_params = path_scope_sql(
            scope.path_prefix, scope.exclusion, column="a.relative_path"
        )
        where.append("1 = 1" + scoped)
        params.extend(scoped_params)
    if request.path_contains and request.path_contains.strip():
        where.append("LOWER(a.relative_path) LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape_like(request.path_contains.strip().lower())}%")
    order = (
        "a.source_id, a.relative_path"
        if request.order == "path"
        else "(a.last_indexed_at IS NULL), a.last_indexed_at DESC, a.relative_path"
    )
    clause = " AND ".join(where)
    columns = "a.id, a.source_id, a.relative_path, a.type, a.size_bytes, a.last_indexed_at"

    admit = reader(context, request.principal, request.principal_groups)
    if admit is None:
        total = int(
            context.state.rows(
                f"SELECT COUNT(*) AS n FROM artifacts a WHERE {clause}", tuple(params)
            )[0]["n"]
        )
        rows = context.state.rows(
            f"SELECT {columns} FROM artifacts a WHERE {clause} ORDER BY {order} LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
    else:
        readable = admit(
            context.state.rows(
                f"SELECT {columns}, a.acl FROM artifacts a WHERE {clause} ORDER BY {order}",
                tuple(params),
            )
        )
        total = len(readable)
        rows = readable[offset : offset + limit]

    listed = [document_row(row) for row in rows]
    return {
        "knowledge_base": kb_id,
        "documents": listed,
        "total": total,
        "pagination": {
            "limit": limit,
            "offset": offset,
            "returned": len(listed),
            "has_more": offset + len(listed) < total,
        },
        "filters": {
            "source_name": request.source_name,
            "extensions": extensions,
            "path_contains": (request.path_contains or "").strip() or None,
            "order": request.order,
        },
        **({"scope": scope.as_dict()} if scope is not None else {}),
    }


def overview(
    context: ServiceContext,
    knowledge_base: str | None = None,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
) -> dict[str, Any]:
    from pheasant.services import fluid_cut

    cut = fluid_cut.cut_for(context, knowledge_base)
    if cut is not None:
        return fluid_cut.overview(context, cut)
    kb_id = context.knowledge_base(knowledge_base)
    from pheasant.registry.source_registry import SourceRegistry
    from pheasant.services import kb_scope, portability

    registered = [
        row
        for row in kb_scope.visible_rows(
            context,
            kb_id,
            SourceRegistry(context.config, context.state).list_sources(limit=10_000),
        )
        if not str(row.get("name") or "").startswith("__")
    ]
    owned, owned_params = kb_scope.artifact_clause(context, kb_id)
    rows = context.state.rows(
        "SELECT a.id, a.source_id, a.relative_path, a.size_bytes, a.last_indexed_at"
        + (", a.acl" if context.config.security.acl_enforced else "")
        + f" FROM artifacts a WHERE {ARTIFACT_SCOPE}{owned}",
        (MEMORY_ARTIFACT_TYPE, *owned_params),
    )
    admit = reader(context, principal, principal_groups)
    if admit is not None:
        rows = admit(rows)

    per_source: Counter[str] = Counter()
    bytes_per_source: Counter[str] = Counter()
    latest: dict[str, str] = {}
    extensions: Counter[str] = Counter()
    for row in rows:
        source = str(row["source_id"])
        per_source[source] += 1
        bytes_per_source[source] += int(row["size_bytes"] or 0)
        indexed = row["last_indexed_at"]
        if indexed and str(indexed) > latest.get(source, ""):
            latest[source] = str(indexed)
        extensions[extension_of(row["relative_path"])] += 1

    sources = []
    for row in registered:
        name = str(row["name"])
        health = row.get("health")
        sources.append(
            {
                "name": name,
                "type": row.get("type"),
                "enabled": bool(row.get("enabled")),
                "status": row.get("last_status"),
                "health_percent": health["percent"] if health else None,
                "last_indexed_at": row.get("last_indexed_at") or latest.get(name),
                "documents": per_source.get(name, 0),
                "size_bytes": bytes_per_source.get(name, 0),
            }
        )
    common = sorted(extensions.items(), key=lambda item: (-item[1], item[0]))[:MAX_EXTENSIONS]
    folded = sum(extensions.values()) - sum(count for _, count in common)
    by_extension = [{"extension": ext, "documents": count} for ext, count in common]
    if folded:
        by_extension.append({"extension": "other", "documents": folded})
    name, description = _identity(context, kb_id)
    return {
        "knowledge_base": kb_id,
        "name": name,
        "description": description,
        "sources": sources,
        "totals": {
            "sources": len(sources),
            "documents": len(rows),
            "size_bytes": sum(bytes_per_source.values()),
        },
        "by_extension": by_extension,
        "last_indexed_at": max(latest.values(), default=None),
        "portability": portability.describe(context, kb_id),
    }


def _identity(context: ServiceContext, kb_id: str) -> tuple[str, str | None]:
    if kb_id != context.config.knowledge_base_id:
        rows = context.state.rows(
            "SELECT name, description FROM knowledge_bases WHERE id=?", (kb_id,)
        )
        if rows:
            return str(rows[0]["name"] or kb_id), rows[0]["description"]
    return context.config.knowledge_base_name, context.config.pheasant.description


def normalize_extensions(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [part for part in raw.replace(",", " ").split() if part]
    out: list[str] = []
    for value in raw:
        text = str(value or "").strip().lower()
        if not text:
            continue
        text = text if text.startswith(".") else f".{text}"
        if not text[1:].replace("_", "").replace("-", "").isalnum():
            raise InvalidRequest(f"not a file extension: {value!r}")
        if text not in out:
            out.append(text)
    return out


def extension_of(path: Any) -> str:
    suffix = PurePosixPath(str(path or "")).suffix.lower()
    return suffix or "(none)"


def document_row(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "source": row["source_id"],
        "path": row["relative_path"],
        "type": row["type"],
        "extension": extension_of(row["relative_path"]),
        "size_bytes": row["size_bytes"],
        "last_indexed_at": row["last_indexed_at"],
    }


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def reader(context: ServiceContext, principal: str | None, groups: list[str] | None) -> Any:
    security = context.config.security
    if not security.acl_enforced:
        return None
    from pheasant.security.acl import is_allowed
    from pheasant.services.graph import _identities

    identities = _identities(context, principal, groups)
    default_public = security.default_visibility != "private"

    def admit(rows: list[Any]) -> list[Any]:
        return [
            row for row in rows if is_allowed(row["acl"], identities, default_public=default_public)
        ]

    return admit
