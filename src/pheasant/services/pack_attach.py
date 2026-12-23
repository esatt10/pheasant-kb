from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pheasant.config.schema import FILESYSTEM_SOURCE_TYPES, SourceType
from pheasant.packs import SOURCE_TYPE
from pheasant.registry.source_registry import SourceRegistry
from pheasant.security.authorization import require_permission
from pheasant.services import ServiceContext, audit, kb_scope, portability
from pheasant.services.errors import InvalidRequest, SourceNotFound
from pheasant.sync import attached

UNUSED = "/unused"


@dataclass(frozen=True)
class AttachRequest:
    source: str
    path: str | None = None
    urls: tuple[str, ...] = ()
    connection: str | None = None
    knowledge_base: str | None = None


def request_for(source: str, place: str | None, knowledge_base: str) -> AttachRequest:
    where = (place or "").strip()
    urls = tuple(where.split()) if where.startswith(("http://", "https://")) else ()
    return AttachRequest(
        source=source,
        path=where if where and not urls else None,
        urls=urls,
        knowledge_base=knowledge_base,
    )


def _source(context: ServiceContext, name: str, knowledge_base: str | None) -> dict[str, Any]:
    kb_id = context.knowledge_base(knowledge_base)
    row = context.state.get_source(name) if name else None
    if not row or str(row["name"]).startswith("__"):
        raise SourceNotFound(name)
    kb_scope.require_source(context, kb_id, str(row["name"]))
    return dict(row)


def attach(context: ServiceContext, request: AttachRequest) -> dict[str, Any]:
    require_permission("sources.manage")
    row = _source(context, request.source, request.knowledge_base)
    name = str(row["name"])
    held = portability._config(row)
    pack = dict(held.get("pack") or {})
    if row["type"] != SOURCE_TYPE:
        raise InvalidRequest(f"{name} already reads from its own place")
    portability._require_owner(context, name)
    origin = dict(pack.get("origin") or {})
    kind = str(origin.get("type") or SourceType.DOCUMENT_FOLDER.value)
    payload: dict[str, Any] = {
        "name": name,
        "type": kind,
        "path": UNUSED,
        "enabled": True,
        "sync": {"schedule": "auto"},
        "sharing": held.get("sharing") or {},
        "pack": {**pack, "attached": True},
        **{key: origin[key] for key in ("include", "exclude", "max_depth") if origin.get(key)},
    }
    known = {member.value for member in SourceType}
    if kind in known and SourceType(kind) in FILESYSTEM_SOURCE_TYPES:
        if not request.path and not origin.get("clone_url"):
            raise InvalidRequest(f"{name} was read from a folder; send the path it has here")
        if request.path:
            from pheasant.security.path_policy import resolve_source_path

            payload["path"] = str(resolve_source_path(request.path, context.config))
        else:
            payload["repo"] = {"clone_url": origin["clone_url"]}
    elif urls := list(request.urls or origin.get("urls") or []):
        payload["urls"] = urls
    elif not request.connection:
        raise InvalidRequest(f"{name} is read through a connection; send one, or its addresses")
    if request.connection:
        payload["connector"] = {"connection": request.connection}
    attached.begin(context.state, name, datetime.now(UTC).isoformat(timespec="seconds"))
    SourceRegistry(context.config, context.state).install(payload)
    audit.record(
        context.state,
        "source.attached",
        "source",
        name,
        knowledge_base=context.knowledge_base(request.knowledge_base),
        details={"type": kind},
    )
    started = context.indexing.start_sync(name)
    return {**describe(context, name), "sync": started}


def confirm(
    context: ServiceContext, name: str, knowledge_base: str | None = None
) -> dict[str, Any]:
    require_permission("sources.manage")
    row = _source(context, name, knowledge_base)
    source = str(row["name"])
    found = attached.review(context.state, source)
    if found is None or found["status"] != "needs_review":
        raise InvalidRequest(f"{source} has nothing waiting for review")
    portability._require_owner(context, source)
    attached.settle(context.state, source)
    audit.record(
        context.state,
        "source.attach_confirmed",
        "source",
        source,
        knowledge_base=context.knowledge_base(knowledge_base),
        details={"missing": found.get("missing")},
    )
    started = context.indexing.start_sync(source)
    return {**describe(context, source), "sync": started}


def describe(context: ServiceContext, name: str) -> dict[str, Any]:
    row = context.state.get_source(name) or {}
    pack = portability._config(row).get("pack") or {}
    found = attached.review(context.state, name)
    if row.get("type") == SOURCE_TYPE:
        status, following = (
            "detached",
            {
                "action": "attach it to a folder, address or connection here to keep it up to date",
                "who": "anyone who can manage sources",
            },
        )
    elif found and found["status"] == "needs_review":
        status, following = (
            "needs review",
            {
                "action": f"{found['missing']} documents are not in the attached place: confirm "
                "to remove them, or attach the right place",
                "who": "whoever attached it",
            },
        )
    else:
        status, following = ("catching up" if found else "attached", None)
    return {
        "source": name,
        "status": status,
        "from_pack": pack.get("digest") or None,
        **({"review": found} if found and found["status"] == "needs_review" else {}),
        "next": following,
    }
