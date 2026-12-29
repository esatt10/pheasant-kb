from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qs, unquote

from fastapi import FastAPI
from pydantic import BaseModel, Field

from pheasant.api import a2a_routes, offload, served_routes
from pheasant.registry.kb_names import KB_ID, owner_of
from pheasant.services import kb_scope
from pheasant.services import knowledge_bases as kb_service
from pheasant.services.errors import (
    CompositionUnsupported,
    KnowledgeBaseScopeUnsupported,
    ReadOnlyComposition,
    ServedQueryOnly,
    SourceNotFound,
    StateStoreUnavailable,
    UnknownKnowledgeBase,
)

HEADER = "x-pheasant-knowledge-base"
CAPABILITIES_HEADER = "x-pheasant-capabilities"
_VIRTUAL_POST_READ_PATHS = re.compile(
    r"^/(?:api/)?(?:search(?:/batch)?|tables/(?:describe|query|ask)"
    r"|sources/[^/]+/exports|knowledge-bases(?:/.*)?|assistant/chat(?:/stream)?|mcp(?:/.*)?)/?$"
)
_HOME_PATHS = re.compile(
    r"^/(?:api/)?(?:watches|gaps|activity|entities|conflicts|jobs"
    r"|assistant/(?:status|visual|chat/answers)|live-sources|ingest/monitor"
    r"|telemetry/ui)(?:/.*)?$"
)
_HOME_WRITES = re.compile(
    r"^/(?:api/)?(?:watches|gaps|assistant/visual|telemetry/ui|agent/(?:talk|actions))(?:/.*)?$"
)
_PREFIX = re.compile(r"^(/api)?/k/([^/]+)(/.*)?$")
_SOURCE_PATHS = re.compile(r"^/(?:api/)?(?:sources|sync/pipelines)/([^/]+)")
_SOURCE_QUERY = ("source", "source_name")
_UNSCOPED = re.compile(r"^/(?:api/)?graph/export(?:/|$)")
_TAXONOMY = re.compile(r"^/(?:api/)?taxonomy/?$")
_SOURCE_WORDS = {"upload", "quick-add", "types", "defaults"}
_INTERNAL = re.compile(r"^/(?:api/)?internal(?:/|$)")


class CreateBody(BaseModel):
    name: str
    description: str | None = None
    ttl_days: int | None = None
    visibility: str = "everyone"
    template: str = "empty"
    copy_from: str | None = None
    sources: list[str] = Field(default_factory=list)
    workspace: str | None = None


class RemoveNowBody(BaseModel):
    confirm: str | None = None
    acknowledge_dependents: bool = False


class AccessBody(BaseModel):
    visibility: str | None = None
    owner: str | None = None
    add_members: list[str] = Field(default_factory=list)
    remove_members: list[str] = Field(default_factory=list)


class DefaultBody(BaseModel):
    knowledge_base: str | None = None
    create: bool = False
    name: str | None = None
    visibility: str | None = None


class PrivateMarkBody(BaseModel):
    source: str
    path: str = ""
    private: bool = True
    folder: bool = True
    knowledge_base: str | None = None


class UpdateBody(BaseModel):
    name: str | None = None
    description: str | None = None
    ttl_days: int | None = None
    visibility: str | None = None
    pinned: bool | None = None


def register_knowledge_base_routes(app: FastAPI, *, services: Any, remove_source: Any) -> None:
    app.state.remove_source = remove_source

    @app.get(
        "/knowledge-bases",
        description="Transport adapter. The operation is `services.knowledge_bases.list_all`.",
    )
    def list_knowledge_bases(include_archived: bool = True, composition_v1: bool = False) -> dict:
        negotiated = composition_v1 or kb_scope.has_capability("composition_v1")
        return {
            "knowledge_bases": kb_service.list_all(
                services,
                include_archived=include_archived,
                composition_v1=negotiated,
            ),
            "configured": services.config.knowledge_base_id,
        }

    @app.post("/knowledge-bases")
    def create_knowledge_base(body: CreateBody) -> dict:
        return kb_service.create(
            services,
            kb_service.CreateRequest(
                name=body.name,
                description=body.description,
                ttl_days=body.ttl_days,
                visibility=body.visibility,
                template=body.template,
                copy_from=body.copy_from,
                sources=list(body.sources),
                workspace=body.workspace,
                actor="ui",
                transport="http",
            ),
        )

    @app.get(
        "/knowledge-bases/access",
        description=(
            "Who can open each knowledge base. The operation is `services.kb_access.access_map`."
        ),
    )
    def knowledge_base_access() -> dict:
        from pheasant.services import kb_access

        return kb_access.access_map(services)

    @app.put(
        "/knowledge-bases/{kb_id}/access",
        description=(
            "Visibility, owner and members in one change (`services.kb_access.set_access`)."
        ),
    )
    def set_knowledge_base_access(kb_id: str, body: AccessBody) -> dict:
        from pheasant.services import kb_access

        return kb_access.set_access(
            services,
            kb_id,
            kb_access.AccessChange(
                visibility=body.visibility,
                owner=body.owner,
                add_members=list(body.add_members),
                remove_members=list(body.remove_members),
            ),
        )

    @app.get(
        "/me/default-knowledge-base",
        description="Your default knowledge base (`services.default_kb.describe`).",
    )
    def my_default_knowledge_base() -> dict:
        from pheasant.services import default_kb

        return default_kb.describe(services)

    @app.put(
        "/me/default-knowledge-base",
        description="Set or create your default knowledge base (`services.default_kb`).",
    )
    def set_my_default_knowledge_base(body: DefaultBody) -> dict:
        from pheasant.services import default_kb

        return default_kb.set_default(
            services,
            default_kb.DefaultRequest(
                knowledge_base=body.knowledge_base,
                create=body.create,
                name=body.name,
                visibility=body.visibility,
            ),
        )

    @app.patch(
        "/documents/private",
        description="Mark a folder or document private or shared (`services.private_visibility`).",
    )
    def mark_documents_private(body: PrivateMarkBody) -> dict:
        from pheasant.services import private_visibility

        return private_visibility.set_visibility(
            services,
            private_visibility.VisibilityRequest(
                target="folder" if body.folder else "document",
                knowledge_base=body.knowledge_base,
                source=body.source,
                path=body.path,
                private=body.private,
            ),
        )

    @app.get("/knowledge-bases/overview")
    def knowledge_base_overview() -> dict:
        return kb_service.overview(services)

    @app.get("/knowledge-bases/{kb_id}")
    def describe_knowledge_base(kb_id: str) -> dict:
        return kb_service.describe(services, kb_id)

    @app.patch("/knowledge-bases/{kb_id}")
    def update_knowledge_base(kb_id: str, body: UpdateBody) -> dict:
        return kb_service.update(
            services,
            kb_id,
            kb_service.UpdateRequest(
                name=body.name,
                description=body.description,
                ttl_days=body.ttl_days,
                visibility=body.visibility,
                pinned=body.pinned,
            ),
        )

    @app.get("/knowledge-bases/{kb_id}/removal-impact")
    def knowledge_base_removal_impact(kb_id: str) -> dict:
        return kb_service.removal_impact(services, kb_id)

    @app.delete(
        "/knowledge-bases/{kb_id}",
        description=(
            "Schedules the removal; `cancel-removal` undoes it until the grace period ends."
        ),
    )
    def remove_knowledge_base(kb_id: str, acknowledge_dependents: bool = False) -> dict:
        from pheasant.services import asking_first

        asked = asking_first.base(services, kb_id, "api")
        return asked or kb_service.schedule_purge(services, kb_id, acknowledge_dependents)

    @app.post(
        "/knowledge-bases/{kb_id}/remove-now",
        description=(
            "An admin's override of the grace period; `confirm` names the knowledge base again."
        ),
    )
    def remove_knowledge_base_now(kb_id: str, body: RemoveNowBody) -> dict:
        from pheasant.services import asking_first

        asking_first.person_only(services, "api")
        return kb_service.remove_now(
            services, kb_id, body.confirm, remove_source, body.acknowledge_dependents
        )

    @app.post("/knowledge-bases/{kb_id}/archive")
    def archive_knowledge_base(kb_id: str) -> dict:
        return kb_service.archive(services, kb_id)

    @app.post("/knowledge-bases/{kb_id}/restore")
    def restore_knowledge_base(kb_id: str) -> dict:
        return kb_service.restore(services, kb_id)

    @app.post("/knowledge-bases/{kb_id}/cancel-removal")
    def cancel_knowledge_base_removal(kb_id: str) -> dict:
        return kb_service.cancel_purge(services, kb_id)


def _refusal(error: Exception) -> tuple[int, bytes]:
    body = {
        "detail": str(error),
        "code": getattr(error, "code", "INVALID_REQUEST"),
        "retryable": bool(getattr(error, "retryable", False)),
    }
    return int(getattr(error, "status", 400)), json.dumps(body).encode()


class KnowledgeBaseBinding:
    def __init__(self, app: Any, *, services: Any) -> None:
        self.app = app
        self.services = services

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        if _INTERNAL.match(path):
            await self.app(scope, receive, send)
            return
        requested: str | None = None
        match = _PREFIX.match(path)
        agent = a2a_routes.named_agent(path)
        if agent is not None:
            requested = self._published(agent)
        elif match:
            requested = match.group(2)
            rest = (match.group(1) or "") + (match.group(3) or "/")
            scope = dict(scope)
            scope["path"] = rest
            raw = scope.get("raw_path")
            if isinstance(raw, bytes):
                scope["raw_path"] = rest.encode()
            path = rest
        else:
            for name, value in scope.get("headers") or []:
                if name == HEADER.encode():
                    requested = value.decode("latin-1").strip() or None
                    break
        configured = self.services.config.knowledge_base_id
        if requested and requested == self.services.config.knowledge_base_alias:
            requested = configured
        kb_id = requested or configured
        query = scope.get("query_string") or b""
        parsed = parse_qs(query.decode("latin-1")) if query else {}
        caps: set[str] = set()
        for name, value in scope.get("headers") or []:
            if name == CAPABILITIES_HEADER.encode():
                for part in value.decode("latin-1").split(","):
                    token_name = part.strip()
                    if token_name:
                        caps.add(token_name)
        for val in parsed.get("composition_v1") or []:
            if val.strip().lower() in {"1", "true", "yes"}:
                caps.add("composition_v1")
        if kb_id == configured:
            refusal = self._check(scope, path, kb_id, configured, parsed, caps)
        else:
            try:
                refusal = await offload.lookup(
                    self._check, scope, path, kb_id, configured, parsed, caps
                )
            except offload.LookupTimedOut as slow:
                refusal = _refusal(StateStoreUnavailable(str(slow)))
        if refusal is not None:
            if scope["type"] == "http":
                await self._send(send, *refusal)
            else:
                await send({"type": "websocket.close", "code": 4404})
            return
        token = kb_scope.bind(requested)
        cap_token = kb_scope.bind_capabilities(caps)
        home_token = kb_scope.bind_home(bool(requested and _HOME_PATHS.match(path)))
        try:
            await self.app(scope, receive, send)
        finally:
            kb_scope.unbind_home(home_token)
            kb_scope.unbind_capabilities(cap_token)
            kb_scope.unbind(token)

    def _published(self, agent: str) -> str | None:
        if agent == self.services.config.knowledge_base_id or not KB_ID.match(agent):
            return None
        row = kb_scope.lifecycle_row(self.services.state, agent)
        held = row is not None and not kb_scope.is_storage(row) and row.get("status") != "purged"
        return agent if held else None

    def _check(
        self,
        scope: dict,
        path: str,
        kb_id: str,
        configured: str,
        parsed: dict[str, list[str]],
        caps: set[str],
    ) -> tuple[int, bytes] | None:
        is_virtual = False
        if kb_id != configured and served_routes.is_link(self.services, kb_id):
            method = str(scope.get("method") or "GET").upper()
            if served_routes.open_to(path, method):
                return None
            return _refusal(ServedQueryOnly(kb_id))
        if kb_id != configured:
            if not KB_ID.match(kb_id):
                return _refusal(UnknownKnowledgeBase(kb_id))
            row = kb_scope.lifecycle_row(self.services.state, kb_id)
            if row is None or kb_scope.is_storage(row) or row.get("status") == "purged":
                from pheasant.api import composed_binding
                from pheasant.services import fluid_cut

                if fluid_cut.known_virtual_kb(self.services.state, kb_id):
                    is_virtual = True
                    if "composition_v1" not in caps:
                        return _refusal(CompositionUnsupported(kb_id))
                    method = str(scope.get("method") or "GET").upper()
                    if method in {"POST", "PUT", "PATCH", "DELETE"} and not (
                        (method == "POST" and _VIRTUAL_POST_READ_PATHS.match(path))
                        or _HOME_WRITES.match(path)
                        or composed_binding.may_write(path, method)
                    ):
                        return _refusal(ReadOnlyComposition(kb_id))
                else:
                    return _refusal(UnknownKnowledgeBase(kb_id))
        if kb_id != configured and not (is_virtual and _TAXONOMY.match(path)):
            if (_UNSCOPED.match(path) and not is_virtual) or (
                _TAXONOMY.match(path) and not parsed.get("source")
            ):
                return _refusal(KnowledgeBaseScopeUnsupported(kb_id))
        if is_virtual:
            return None
        names: list[str] = []
        found = _SOURCE_PATHS.match(path)
        if found and found.group(1) not in _SOURCE_WORDS:
            names.append(found.group(1))
        for key in _SOURCE_QUERY:
            names.extend(parsed.get(key) or [])
        for name in names:
            name = unquote(name)
            if name and owner_of(name, configured) != kb_id:
                return _refusal(SourceNotFound(name))
        return None

    @staticmethod
    async def _send(send: Any, status: int, body: bytes) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def install_knowledge_base_binding(app: FastAPI, *, services: Any) -> None:
    app.add_middleware(KnowledgeBaseBinding, services=services)
