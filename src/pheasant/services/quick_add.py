from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pheasant.services import ServiceContext
from pheasant.services.errors import ConnectionNotFound, InvalidRequest
from pheasant.services.size_guard import require_room


@dataclass(frozen=True)
class AddTargetRequest:
    target: str
    name: str | None = None
    split: bool = False
    taxonomy: bool = False
    connection: str | None = None
    actor: str = "ui"
    transport: str = "http"
    knowledge_base: str | None = None


def _live_source(context: ServiceContext, name: str) -> Any:
    from pheasant.registry.source_registry import SourceRegistry

    if context.state.source_removed(name):
        return None
    SourceRegistry(context.config, context.state).adopt(name)
    return next((source for source in context.config.sources if source.name == name), None)


def _audit(context: ServiceContext, request: AddTargetRequest, source: str, kind: str) -> None:
    from pheasant.services.audit import source_event

    details = {"target": request.target, "type": kind, "connection": request.connection}
    source_event(
        context.state,
        source,
        "quick_add",
        details,
        actor=request.actor,
        transport=request.transport,
    )


def add_many(
    context: ServiceContext, request: AddTargetRequest, targets: list[str], **checks: Any
) -> dict[str, Any]:
    from dataclasses import replace

    from pheasant.services import address_check
    from pheasant.services.errors import ServiceError
    from pheasant.sync.lanes import expect

    added: dict[str, dict[str, Any]] = {}
    extended: set[str] = set()
    placed: dict[str, str] = {}
    refused: list[dict[str, Any]] = []
    found = address_check.check(context, targets, connection=request.connection, **checks)
    for one in found:
        if not one["readable"]:
            refused.append(one)
            continue
        try:
            done = add_targets(context, replace(request, target=one["address"], name=None))
        except ServiceError as exc:
            detail = {"readable": False, "reason": "invalid", "message": str(exc), "fix": "edit"}
            refused.append({**one, **detail})
            continue
        extended.update(set(done["extended"]) - set(added))
        for source in done["sources"]:
            placed.setdefault(one["address"], source["name"])
            added[source["name"]] = source
            if one["files"] and source["name"] not in extended:
                expect(context.state, source["name"], one["files"])
    return {
        "status": "registered" if added else "refused",
        "knowledge_base": context.knowledge_base(request.knowledge_base),
        "sources": list(added.values()),
        "placed": placed,
        "extended": sorted(extended),
        "refused": refused,
    }


def add_targets(context: ServiceContext, request: AddTargetRequest) -> dict[str, Any]:
    from pheasant.security.authorization import require_permission

    require_permission("sources.manage")
    from pheasant.config.schema import PheasantConfig
    from pheasant.registry.placement import place_all
    from pheasant.registry.source_registry import SourceRegistry
    from pheasant.security.path_policy import (
        PathPolicyError,
        allowed_roots,
        resolve_source_path,
        resolve_under,
    )
    from pheasant.targets import TargetError, fetch_target, merged_urls, resolve_targets

    target_text = (request.target or "").strip()
    if not target_text:
        raise InvalidRequest("name something to add: a path, a URL, or gdrive:")
    if not request.name and not request.connection and not request.split:
        from pheasant.services import media_links

        added = media_links.from_target(context, target_text, request)
        if added is not None:
            return added
    from pheasant.services import knowledge_bases
    from pheasant.services.kb_scope import qualify

    kb_id = context.knowledge_base(request.knowledge_base)
    require_room(context, kb_id)
    knowledge_bases.require_writable(context, kb_id)
    connection = (request.connection or "").strip() or None
    if connection:
        from pheasant.connections import vault

        row = vault.get(context.state, connection)
        if row is None or row.status != "connected":
            raise ConnectionNotFound(connection)
    config = context.config
    materialize_here = context.indexing is None or bool(context.indexing.local)
    if materialize_here:
        base = Path(config.pheasant.state_path)
        clone_root, external = base / "sources", base / "external"
    else:
        base = Path(config.pheasant.workspace_root)
        clone_root, external = base / "sources", base / "external"
    try:
        targets = resolve_targets(
            [target_text],
            clone_root=clone_root,
            workspace=external,
            split=request.split,
            name=request.name,
        )
        targets = [
            target.renamed(qualify(kb_id, target.name, config.knowledge_base_id))
            if qualify(kb_id, target.name, config.knowledge_base_id) != target.name
            else target
            for target in targets
        ]
        if connection:
            for target in targets:
                target.connector = {**(target.connector or {}), "connection": connection}
        placed = place_all(targets, lambda name: _live_source(context, name))
        if materialize_here:
            for _, target, _ in placed:
                fetch_target(target)
    except TargetError as exc:
        raise InvalidRequest(str(exc)) from exc

    registry = SourceRegistry(config, context.state)
    created: list[dict[str, Any]] = []
    extended: set[str] = set()
    for kind, target, existing in placed:
        payload = target.to_source_dict()
        if kind != "new":
            payload = existing.model_dump(mode="json")
            if connection:
                payload["connector"] = {
                    **(payload.get("connector") or {}),
                    "connection": connection,
                }
        if kind == "join":
            payload["urls"] = merged_urls(list(existing.urls), target.urls)
            extended.add(target.name)
        if request.taxonomy:
            payload["taxonomy"] = {**(payload.get("taxonomy") or {}), "enabled": True}
        if target.local:
            try:
                if target.clone_url and not materialize_here:
                    payload["path"] = str(resolve_under(payload["path"], allowed_roots(config)))
                else:
                    payload["path"] = str(resolve_source_path(payload["path"], config))
            except PathPolicyError as exc:
                raise InvalidRequest(str(exc)) from exc
        try:
            source = PheasantConfig.model_validate({"sources": [payload]}).sources[0]
        except (ValueError, TypeError) as exc:
            raise InvalidRequest(f"Invalid source: {exc}") from exc
        registry.register_source(source)
        config.sources = [s for s in config.sources if s.name != source.name]
        config.sources.append(source)
        _audit(context, request, source.name, target.type)
        created.append(payload)
    return {
        "status": "registered",
        "knowledge_base": kb_id,
        "sources": created,
        "extended": sorted(extended),
    }
