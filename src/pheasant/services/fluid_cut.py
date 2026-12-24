from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from pheasant.registry.kb_names import KB_ID

CAPABILITY = "composition_v1"
TASK_PREFIX = "task--"
MAX_UNION = 500
OVERFETCH = 4
MAX_FETCH = 5000


def pilot_enabled() -> bool:
    return os.environ.get("PHEASANT_FLUID_PILOT", "1").strip() != "0"


def pilot_tools_listed() -> bool:
    return os.environ.get("PHEASANT_FLUID_PILOT") == "1"


def is_task_name(name: str) -> bool:
    return name.startswith(TASK_PREFIX)


def _rows(state: Any, sql: str, params: tuple) -> list[Any]:
    try:
        return list(state.rows(sql, params))
    except Exception:
        return []


def known_virtual_kb(state: Any, name: str | None) -> bool:
    name = (name or "").strip()
    if not pilot_enabled() or not name or not KB_ID.match(name):
        return False
    if is_task_name(name):
        found = _rows(
            state, "SELECT 1 AS ok FROM fluid_tasks WHERE id=? LIMIT 1", (name[len(TASK_PREFIX) :],)
        )
    else:
        found = _rows(state, "SELECT 1 AS ok FROM fluid_heads WHERE id=? LIMIT 1", (name,))
    return bool(found)


def native_name(state: Any, name: str) -> bool:
    from pheasant.services import kb_scope

    row = kb_scope.lifecycle_row(state, name)
    return row is not None and not kb_scope.is_storage(row)


def is_virtual(context: Any, name: str | None) -> bool:
    from pheasant.services import kb_scope

    name = (name or "").strip()
    config = context.config
    if not name or name in (config.knowledge_base_id, config.knowledge_base_alias):
        return False
    if kb_scope.names_storage(name) or (KB_ID.match(name) and native_name(context.state, name)):
        return False
    return known_virtual_kb(context.state, name)


def require_capability(name: str, composition_v1: bool = False) -> None:
    from pheasant.services import kb_scope
    from pheasant.services.errors import CompositionUnsupported

    if not (composition_v1 or kb_scope.has_capability(CAPABILITY)):
        raise CompositionUnsupported(name)


def refuse_native(context: Any, name: str) -> None:
    from pheasant.services.errors import ReadOnlyComposition

    if known_virtual_kb(context.state, name):
        require_capability(name)
        raise ReadOnlyComposition(name)


def _digest(documents: Iterable[dict[str, Any]], revision: Any) -> str:
    material = sorted(
        (d["origin"], d["id"], p["source"], p["path"], p.get("sha256") or "")
        for d in documents
        for p in d.get("permitted_paths") or [d]
    )
    return hashlib.sha256(json.dumps([revision, material]).encode()).hexdigest()


def admitted_documents(
    context: Any, documents: tuple[dict[str, Any], ...]
) -> tuple[dict[str, Any], ...]:
    from pheasant.persistence import private_scope

    state = context.state
    if not documents or not private_scope.hidden_sources_possible():
        return documents
    if not private_scope.active(state):
        return documents
    pairs: dict[str, set[str]] = {}
    for document in documents:
        for place in document.get("permitted_paths") or [document]:
            source, path = str(place.get("source") or ""), str(place.get("path") or "")
            if source and path:
                pairs.setdefault(source, set()).add(path)
    seen: set[tuple[str, str]] = set()
    for source, paths in pairs.items():
        clause, params = state.dialect.in_clause("relative_path", sorted(paths))
        seen.update(
            (source, str(row["relative_path"]))
            for row in state.rows(
                f"SELECT relative_path FROM artifacts WHERE source_id = ? AND {clause}",
                (source, *params),
            )
        )
    kept: list[dict[str, Any]] = []
    for document in documents:
        places = document.get("permitted_paths")
        if places:
            allowed = [
                p for p in places if (str(p.get("source") or ""), str(p.get("path") or "")) in seen
            ]
            if allowed:
                kept.append({**document, "permitted_paths": allowed})
        elif (str(document.get("source") or ""), str(document.get("path") or "")) in seen:
            kept.append(document)
    return tuple(kept)


@dataclass(frozen=True)
class ResolvedCut:
    kb_id: str
    kind: str
    documents: tuple[dict[str, Any], ...]
    revision: int | None
    digest: str
    task_id: str | None = None
    task_generation: int | None = None
    lease_expires_at: str | None = None
    origins_named: tuple[str, ...] = ()
    storage: str | None = None
    own_sources: tuple[str, ...] = ()
    unavailable: tuple[str, ...] = ()
    links: tuple[str, ...] = ()
    expression: dict[str, Any] | None = field(default=None, compare=False)
    _by_pair: dict[tuple[str, str], dict[str, Any]] = field(
        default_factory=dict, compare=False, repr=False
    )

    def __post_init__(self) -> None:
        index: dict[tuple[str, str], dict[str, Any]] = {}
        for doc in self.documents:
            for path in doc.get("permitted_paths") or [doc]:
                index[(str(path["source"]), str(path["path"]))] = doc
        object.__setattr__(self, "_by_pair", index)

    @property
    def origins(self) -> tuple[str, ...]:
        found = {str(d["origin"]) for d in self.documents} | set(self.origins_named)
        found.discard(self.kb_id)
        return tuple(sorted(found - set(self.unavailable) - set(self.links)))

    @property
    def allowed_artifacts(self) -> frozenset[str]:
        return frozenset(str(d["id"]) for d in self.documents)

    @property
    def allowed_sources(self) -> frozenset[str]:
        return frozenset(source for source, _ in self._by_pair) | set(self.own_sources)

    @property
    def pairs(self) -> frozenset[tuple[str, str]]:
        return frozenset(self._by_pair)

    @property
    def is_empty(self) -> bool:
        return not self.documents

    def document_for(self, source: str, path: str) -> dict[str, Any] | None:
        return self._by_pair.get((source, path))

    def admits_hit(self, hit: dict[str, Any]) -> bool:
        from pheasant.search.criteria import path_of, source_of

        return (str(source_of(hit) or ""), path_of(hit)) in self._by_pair

    def describe(self) -> dict[str, Any]:
        return {
            "knowledge_base": self.kb_id,
            "composition_mode": self.kind,
            "scope_revision": self.revision,
            "documents": len(self.documents),
            "origins": list(self.origins),
            "digest": self.digest,
            **(
                {"status": "partial", "unavailable": list(self.unavailable)}
                if self.unavailable
                else {}
            ),
            **(
                {
                    "task_id": self.task_id,
                    "task_generation": self.task_generation,
                    "lease_expires_at": self.lease_expires_at,
                }
                if self.kind == "task"
                else {}
            ),
        }


@contextmanager
def _unbound() -> Any:
    from pheasant.services import kb_scope

    with kb_scope.bound_storage(None), kb_scope.unscoped_across():
        yield


def _enforce_endpoint(cut: ResolvedCut) -> None:
    from pheasant.services import kb_scope
    from pheasant.services.errors import KnowledgeBaseNotServedHere

    bounds = kb_scope.endpoint_bounds()
    if bounds is None or not bounds[1]:
        return
    kind, allowed = bounds
    if kind == "kb" and len(allowed) == 1 and allowed[0] != cut.kb_id:
        raise KnowledgeBaseNotServedHere(cut.kb_id, list(allowed))
    if kind == "workspace":
        for origin in (*cut.origins, *cut.unavailable):
            if origin not in allowed:
                raise KnowledgeBaseNotServedHere(origin, list(allowed))


def builder(context: Any) -> tuple[Any, str]:
    from pheasant.services import fluid

    with _unbound():
        try:
            return fluid.builder_context(context)
        except ValueError as exc:
            from pheasant.security.authorization import PermissionDenied

            raise PermissionDenied("knowledge.use") from exc


def home(context: Any, name: str) -> str:
    from pheasant.services import kb_scope
    from pheasant.services.errors import ReadOnlyComposition, UnknownKnowledgeBase

    require_capability(name)
    if is_task_name(name):
        raise ReadOnlyComposition(name)
    service, actor = builder(context)
    origins = _leaf_origins(service, actor, name)
    if not origins:
        raise UnknownKnowledgeBase(name)
    limited = [
        kb
        for kb in origins
        if (kb_scope.lifecycle_row(context.state, kb) or {}).get("visibility", "everyone")
        != "everyone"
    ]
    if limited:
        return limited[0]
    configured = context.config.knowledge_base_id
    return configured if configured in origins else origins[0]


def owner_of_settings(context: Any, knowledge_base: str | None) -> str:
    from pheasant.services import kb_scope

    name = (knowledge_base or "").strip() or kb_scope.requested() or ""
    return home(context, name) if is_virtual(context, name) else context.knowledge_base(name)


def resolve(context: Any, name: str, *, composition_v1: bool = False) -> ResolvedCut:
    from pheasant.services.errors import UnknownKnowledgeBase

    name = (name or "").strip()
    if not is_virtual(context, name):
        raise UnknownKnowledgeBase(name)
    require_capability(name, composition_v1)
    service, actor = builder(context)
    missing: set[str] = set()
    with _unbound():
        if is_task_name(name):
            cut = _resolve_task(context, service, actor, name)
            _enforce_endpoint(cut)
            return cut
        try:
            scope = service.explain(actor, name, missing=missing)
        except ValueError:
            raise UnknownKnowledgeBase(name) from None
    documents = admitted_documents(context, tuple(scope["documents"].get(name) or []))
    from pheasant.services import composed_storage, served_links

    named = _leaf_origins(service, actor, name)
    storage, own_sources, own = composed_storage.contents(context, actor, name)
    cut = ResolvedCut(
        kb_id=name,
        kind="composition",
        documents=(*documents, *own),
        storage=storage,
        own_sources=tuple(own_sources),
        unavailable=tuple(sorted(missing)),
        revision=scope.get("revision"),
        digest=_digest(documents, [scope.get("revision"), scope.get("revisions")]),
        origins_named=named,
        links=tuple(n for n in named if served_links.find(context, n) and n not in missing),
        expression=_expression(service, actor, name),
    )
    _enforce_endpoint(cut)
    return cut


def _expression(service: Any, actor: str, name: str) -> dict[str, Any] | None:
    try:
        with service.state.backend.conn as conn:
            heads = service._heads(conn, actor)
    except Exception:
        return None
    found = heads.get(name)
    return found[1] if found and isinstance(found[1], dict) else None


def selectors(cut: ResolvedCut) -> list[dict[str, Any]]:
    expr = cut.expression
    if not expr:
        return []
    if expr.get("type") == "union":
        return [item for item in expr.get("items") or [] if isinstance(item, dict)]
    return [expr]


def _leaf_origins(service: Any, actor: str, name: str) -> tuple[str, ...]:
    found: set[str] = set()
    try:
        with service.state.backend.conn as conn:
            heads = service._heads(conn, actor)
    except Exception:
        return ()

    def walk(expr: Any, depth: int, seen: frozenset[str]) -> None:
        if depth > 8 or not isinstance(expr, dict):
            return
        if expr.get("type") == "leaf" and isinstance(expr.get("kb"), str):
            found.add(expr["kb"])
        if expr.get("type") == "ref" and expr.get("id") in heads and expr["id"] not in seen:
            walk(heads[expr["id"]][1], depth + 1, seen | {expr["id"]})
        for key in ("input", "selector"):
            walk(expr.get(key), depth + 1, seen)
        for item in expr.get("items") or []:
            walk(item, depth + 1, seen)
        for rule in expr.get("rules") or []:
            walk(rule, depth + 1, seen)

    if name in heads:
        walk(heads[name][1], 1, frozenset({name}))
    return tuple(sorted(found))


def _resolve_task(context: Any, service: Any, actor: str, name: str) -> ResolvedCut:
    from pheasant.services import fluid_canvas
    from pheasant.services.errors import TaskExpired, UnknownKnowledgeBase

    task_id = name[len(TASK_PREFIX) :]
    tasks = fluid_canvas.Tasks(service, actor)
    with service.state.backend.conn as conn:
        found = conn.execute(
            "SELECT id,composition_id,generation,status,created_at,expires_at,"
            "scope_json,spec_json FROM fluid_tasks WHERE owner=? AND id=?",
            (actor, task_id),
        ).fetchone()
    if not found:
        raise UnknownKnowledgeBase(name)
    try:
        with service.state.backend.conn as conn:
            row = tasks._row(conn, task_id)
    except ValueError as exc:
        if "expired" in str(exc) or "unavailable or expired" in str(exc):
            raise TaskExpired(name) from None
        raise UnknownKnowledgeBase(name) from None
    scope = json.loads(row["scope_json"])
    documents = admitted_documents(
        context, tuple(scope["documents"].get(row["composition_id"]) or [])
    )
    return ResolvedCut(
        kb_id=name,
        kind="task",
        documents=documents,
        revision=int(row["generation"]),
        digest=_digest(documents, [row["generation"], scope.get("revisions")]),
        task_id=task_id,
        task_generation=int(row["generation"]),
        lease_expires_at=row["expires_at"],
    )


def verify_unchanged(context: Any, cut: ResolvedCut) -> None:
    from pheasant.services.errors import CompositionChanged, ServiceError

    try:
        again = resolve(context, cut.kb_id, composition_v1=True)
    except ServiceError:
        raise CompositionChanged(cut.kb_id) from None
    if again.digest != cut.digest:
        raise CompositionChanged(cut.kb_id)


def list_virtual(context: Any) -> list[dict[str, Any]]:
    if not pilot_enabled():
        return []
    try:
        service, actor = builder(context)
    except Exception:
        return []
    entries: list[dict[str, Any]] = []
    configured = context.config.knowledge_base_id
    try:
        heads = service.list(actor)
    except Exception:
        heads = []
    for head in heads:
        name = str(head["id"])
        if not KB_ID.match(name) or name == configured or native_name(context.state, name):
            continue
        try:
            cut = resolve(context, name, composition_v1=True)
        except Exception:
            continue
        entries.append(_entry(cut, name))
    try:
        with service.state.backend.conn as conn:
            rows = conn.execute(
                "SELECT id FROM fluid_tasks WHERE owner=? AND status='active' ORDER BY id",
                (actor,),
            ).fetchall()
    except Exception:
        rows = []
    for row in rows:
        name = TASK_PREFIX + str(row[0])
        if not KB_ID.match(name):
            continue
        try:
            cut = resolve(context, name, composition_v1=True)
        except Exception:
            continue
        entries.append(_entry(cut, f"Task {row[0]}"))
    return entries


def _entry(cut: ResolvedCut, label: str) -> dict[str, Any]:
    return {
        "id": cut.kb_id,
        "name": label,
        "description": None,
        "updated_at": None,
        "source_count": len(cut.allowed_sources),
        "status": "composed",
        "last_indexed_at": None,
        "documents": len(cut.documents),
        "bytes": 0,
        "kind": "task" if cut.kind == "task" else "composed",
        "lifecycle": "active",
        "visibility": "owner",
        "owner": None,
        "expires_at": cut.lease_expires_at,
        "purge_after": None,
        "pinned": False,
        "created_at": None,
        "copied_from": None,
        "composition_mode": "reference",
        "lifetime_mode": "leased" if cut.kind == "task" else "saved",
        "scope_revision": cut.revision,
        "lease_expires_at": cut.lease_expires_at,
        "origins": list(cut.origins),
        **({"unavailable": list(cut.unavailable)} if cut.unavailable else {}),
        **({"served_parts": list(cut.links)} if cut.links else {}),
        "read_only": True,
    }


@dataclass(frozen=True)
class Union:
    native: tuple[str, ...]
    cuts: tuple[ResolvedCut, ...]

    @property
    def names(self) -> list[str]:
        return [*self.native, *(cut.kb_id for cut in self.cuts)]

    @property
    def retrieval_names(self) -> list[str]:
        names = list(self.native)
        for cut in self.cuts:
            held = [cut.storage] if cut.storage else []
            names.extend(kb for kb in [*cut.origins, *held] if kb not in names)
        return names

    @property
    def is_empty(self) -> bool:
        return not self.native and all(cut.is_empty for cut in self.cuts)

    def tag(self, context: Any, hit: dict[str, Any]) -> dict[str, Any] | None:
        from pheasant.search.criteria import path_of, source_of
        from pheasant.services import kb_scope

        source, path = str(source_of(hit) or ""), path_of(hit)
        owner = kb_scope.owner_of(source, context.config.knowledge_base_id)
        if owner in self.native:
            return {**hit, "knowledge_base": owner}
        for cut in self.cuts:
            doc = cut.document_for(source, path)
            if doc is not None:
                return {
                    **hit,
                    "knowledge_base": cut.kb_id,
                    "origin": doc["origin"],
                    "permitted_paths": doc.get("permitted_paths") or [],
                }
        return None

    def describe(self) -> dict[str, Any]:
        return {
            "knowledge_bases": self.names,
            "native": list(self.native),
            "compositions": [cut.describe() for cut in self.cuts],
        }


def resolve_union(context: Any, names: Iterable[str], *, composition_v1: bool = False) -> Union:
    from pheasant.services import workspace_search
    from pheasant.services.errors import ScopeLimitExceeded

    wanted = [str(n or "").strip() for n in names if str(n or "").strip()]
    wanted = list(dict.fromkeys(wanted))
    if len(wanted) > MAX_UNION:
        raise ScopeLimitExceeded(
            f"A union names at most {MAX_UNION} knowledge bases; name fewer than {len(wanted)}."
        )
    virtual = [n for n in wanted if is_virtual(context, n)]
    native_wanted = [n for n in wanted if n not in virtual]
    native = workspace_search.knowledge_bases(context, native_wanted) if native_wanted else []
    from pheasant.services import kb_scope
    from pheasant.services.errors import KnowledgeBaseNotServedHere

    bounds = kb_scope.endpoint_bounds()
    if bounds is not None and bounds[1]:
        allowed = bounds[1]
        for kb in native:
            if kb not in allowed:
                raise KnowledgeBaseNotServedHere(kb, list(allowed))
    cuts = tuple(resolve(context, n, composition_v1=composition_v1) for n in virtual)
    return Union(native=tuple(native), cuts=cuts)


def involves_virtual(context: Any, single: str | None, many: Iterable[str] | None) -> bool:
    from pheasant.services import kb_scope

    if not pilot_enabled():
        return False
    if many:
        return any(is_virtual(context, str(n or "")) for n in many)
    named = (single or "").strip() or kb_scope.requested()
    return bool(named) and is_virtual(context, named)


def union_for(
    context: Any, single: str | None, many: Iterable[str] | None, composition_v1: bool = False
) -> Union:
    from pheasant.services import kb_scope

    if many:
        return resolve_union(context, many, composition_v1=composition_v1)
    named = (single or "").strip() or kb_scope.requested() or ""
    return Union(native=(), cuts=(resolve(context, named, composition_v1=composition_v1),))


def verify_union(context: Any, union: Union) -> None:
    for cut in union.cuts:
        verify_unchanged(context, cut)


def CutSearcher(inner: Any, context: Any, union: Union) -> Any:  # noqa: N802
    from pheasant.services import fluid_cut_views

    return fluid_cut_views.CutSearcher(inner, context, union)


def exact_rows(context: Any, cut: ResolvedCut, query: str, limit: int) -> list[dict[str, Any]]:
    from pheasant.services import fluid_cut_views

    return fluid_cut_views.exact_rows(context, cut, query, limit)


def search(context: Any, request: Any) -> dict[str, Any]:
    from pheasant.services import fluid_cut_views

    return fluid_cut_views.search(context, request)


def search_batch(context: Any, request: Any, queries: tuple[str, ...]) -> dict[str, Any]:
    from pheasant.services import fluid_cut_views

    return fluid_cut_views.search_batch(context, request, queries)


def documents(context: Any, cut: ResolvedCut, request: Any) -> dict[str, Any]:
    from pheasant.services import fluid_cut_views

    return fluid_cut_views.documents(context, cut, request)


def overview(context: Any, cut: ResolvedCut) -> dict[str, Any]:
    from pheasant.services import fluid_cut_views

    return fluid_cut_views.overview(context, cut)


def _artifact_rows(context: Any, cut: ResolvedCut) -> list[dict[str, Any]]:
    from pheasant.services import fluid_cut_views

    return fluid_cut_views.artifact_rows(context, cut)


def cut_for(context: Any, knowledge_base: str | None) -> ResolvedCut | None:
    from pheasant.services import fluid_cut_views

    return fluid_cut_views.cut_for(context, knowledge_base)


def maybe_search(context: Any, request: Any) -> dict[str, Any] | None:
    if involves_virtual(context, request.knowledge_base, request.knowledge_bases):
        return search(context, request)
    return None


def maybe_search_batch(
    context: Any, request: Any, queries: tuple[str, ...]
) -> dict[str, Any] | None:
    if involves_virtual(context, request.criteria.knowledge_base, request.criteria.knowledge_bases):
        return search_batch(context, request, queries)
    return None


def prepare_answer(context: Any, request: Any) -> tuple[Any, str, Any, Any, Any]:
    if request.knowledge_bases or involves_virtual(context, request.knowledge_base, None):
        union = union_for(
            context, request.knowledge_base, request.knowledge_bases, request.composition_v1
        )
        return union, context.config.knowledge_base_id, None, None, None
    from pheasant.services import artifacts, kb_scope

    kb_id = context.knowledge_base(request.knowledge_base)
    named = artifacts.scope_in(
        context, kb_id, request.artifacts, request.source_name, request.source_names
    )
    source_name, source_names, exclude_sources = kb_scope.scope(
        context.state, kb_id, context.config.knowledge_base_id, *named
    )
    return None, kb_id, source_name, source_names, exclude_sources
