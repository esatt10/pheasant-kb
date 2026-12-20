"""Composed and task knowledge bases: a saved selection read as a knowledge base.

A *composed* knowledge base is one of the caller's saved compositions
(``services/fluid.py``) named where a knowledge base is named: the switcher,
``X-Pheasant-Knowledge-Base``, ``knowledge_base`` / ``knowledge_bases`` on a
search or an answer, ``/k/<id>/mcp``. A *task* knowledge base
(``task--<id>``) is a leased task workspace (``services/fluid_canvas.py``)
named the same way until its lease runs out.

Neither owns a source, a cursor or a writer. Each resolves, per call, to a
*cut*: the exact authorized document revisions its expression selects now,
re-read with the caller's current access. That cut is the whole contract:

* **Reading.** Search and answers run the ordinary hybrid retrieval over the
  sources the cut spans and keep only hits whose ``(source, path)`` the cut
  admits (:class:`CutSearcher`). A cut whose best passages the hybrid arms do
  not rank high enough is filled from an exact lexical pass over just its
  revisions, so a small cut inside a large source still answers.
* **Freshness.** The cut is resolved again after retrieval; a changed
  selection, access or revision refuses the result (``COMPOSITION_CHANGED``)
  rather than delivering evidence the caller may no longer read.
* **Writing.** Refused (``READ_ONLY_COMPOSITION``). What a composed knowledge
  base selects changes in Knowledge Builder, through a previewed plan.
* **Negotiation.** A client names one only after it says ``composition_v1``
  (``X-Pheasant-Capabilities`` or the ``composition_v1`` parameter): a client
  written before compositions would otherwise misread one as a knowledge base
  that owns sources.

Only while the fluid pilot is on (``PHEASANT_FLUID_PILOT=1``); with it off no
name resolves here and every path is the one it was.
"""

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
#: The most knowledge bases, native and composed, one union may name.
MAX_UNION = 500
#: Hits asked of the arms per hit returned, before the cut filters them.
OVERFETCH = 4
MAX_FETCH = 5000


def pilot_enabled() -> bool:
    return os.environ.get("PHEASANT_FLUID_PILOT") == "1"


def is_task_name(name: str) -> bool:
    return name.startswith(TASK_PREFIX)


def _rows(state: Any, sql: str, params: tuple) -> list[Any]:
    try:
        return list(state.rows(sql, params))
    except Exception:  # the pilot's tables do not exist until it is first used
        return []


def known_virtual_kb(state: Any, name: str | None) -> bool:
    """Whether ``name`` could be a composed or task knowledge base here.

    A cheap, unauthenticated existence check for the binding middleware, which
    runs before the caller is known: whose composition it is, and whether the
    caller may read it, is decided by :func:`resolve` once they are.
    """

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


def is_virtual(context: Any, name: str | None) -> bool:
    """A name that is not a native knowledge base but is a known virtual one."""

    from pheasant.services import kb_scope

    name = (name or "").strip()
    config = context.config
    if not name or name in (config.knowledge_base_id, config.knowledge_base_alias):
        return False
    if KB_ID.match(name) and kb_scope.lifecycle_row(context.state, name) is not None:
        return False
    return known_virtual_kb(context.state, name)


def require_capability(name: str, composition_v1: bool = False) -> None:
    from pheasant.services import kb_scope
    from pheasant.services.errors import CompositionUnsupported

    if not (composition_v1 or kb_scope.has_capability(CAPABILITY)):
        raise CompositionUnsupported(name)


def refuse_native(context: Any, name: str) -> None:
    """Called where a native operation met a name with no lifecycle row."""

    from pheasant.services.errors import ReadOnlyComposition

    if known_virtual_kb(context.state, name):
        require_capability(name)
        raise ReadOnlyComposition(name)


# --- the cut ---------------------------------------------------------------


def _digest(documents: Iterable[dict[str, Any]], revision: Any) -> str:
    material = sorted(
        (d["origin"], d["id"], p["source"], p["path"], p.get("sha256") or "")
        for d in documents
        for p in d.get("permitted_paths") or [d]
    )
    return hashlib.sha256(json.dumps([revision, material]).encode()).hexdigest()


@dataclass(frozen=True)
class ResolvedCut:
    """The exact document revisions one composed or task knowledge base selects now."""

    kb_id: str
    kind: str  # "composition" or "task"
    documents: tuple[dict[str, Any], ...]
    revision: int | None
    digest: str
    task_id: str | None = None
    task_generation: int | None = None
    lease_expires_at: str | None = None
    origins_named: tuple[str, ...] = ()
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
        return tuple(sorted(found))

    @property
    def allowed_artifacts(self) -> frozenset[str]:
        return frozenset(str(d["id"]) for d in self.documents)

    @property
    def allowed_sources(self) -> frozenset[str]:
        return frozenset(source for source, _ in self._by_pair)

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
    """The composition store's actor is the caller's, not the virtual name's.

    ``fluid._bind_context`` narrows the origins a resolution may read to the
    requested knowledge base and ``kb_scope.across()``; clearing both keeps
    the actor stable across endpoints while :func:`_enforce_endpoint` applies
    the endpoint's real restriction to the resolved origins.
    """

    from pheasant.services import kb_scope

    with kb_scope.bound(None), kb_scope.unscoped_across():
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
        for origin in cut.origins:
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


def resolve(context: Any, name: str, *, composition_v1: bool = False) -> ResolvedCut:
    """``name``'s cut for the caller now, or the refusal a native name would get."""

    from pheasant.services.errors import UnknownKnowledgeBase

    name = (name or "").strip()
    if not is_virtual(context, name):
        raise UnknownKnowledgeBase(name)
    require_capability(name, composition_v1)
    service, actor = builder(context)
    with _unbound():
        if is_task_name(name):
            cut = _resolve_task(context, service, actor, name)
            _enforce_endpoint(cut)
            return cut
        try:
            scope = service.explain(actor, name)
        except ValueError:
            raise UnknownKnowledgeBase(name) from None
    documents = tuple(scope["documents"].get(name) or [])
    cut = ResolvedCut(
        kb_id=name,
        kind="composition",
        documents=documents,
        revision=scope.get("revision"),
        digest=_digest(documents, [scope.get("revision"), scope.get("revisions")]),
        origins_named=_leaf_origins(service, actor, name),
    )
    _enforce_endpoint(cut)
    return cut


def _leaf_origins(service: Any, actor: str, name: str) -> tuple[str, ...]:
    """The knowledge bases a composition's expression names, empty or not."""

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
            from pheasant.persistence import fluid as metadata

            metadata.lock(conn)
            row = tasks._row(conn, task_id)
    except ValueError as exc:
        if "expired" in str(exc) or "unavailable or expired" in str(exc):
            raise TaskExpired(name) from None
        raise UnknownKnowledgeBase(name) from None
    scope = json.loads(row["scope_json"])
    documents = tuple(scope["documents"].get(row["composition_id"]) or [])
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


# --- listing ---------------------------------------------------------------


def list_virtual(context: Any) -> list[dict[str, Any]]:
    """The caller's composed and live task knowledge bases, as listing entries."""

    from pheasant.services import kb_scope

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
        if (
            not KB_ID.match(name)
            or name == configured
            or kb_scope.lifecycle_row(context.state, name) is not None
        ):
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
        "read_only": True,
    }


# --- a union of native and composed knowledge bases ------------------------


@dataclass(frozen=True)
class Union:
    """What one read spans: native knowledge bases whole, and composed cuts."""

    native: tuple[str, ...]
    cuts: tuple[ResolvedCut, ...]

    @property
    def names(self) -> list[str]:
        return [*self.native, *(cut.kb_id for cut in self.cuts)]

    @property
    def retrieval_names(self) -> list[str]:
        """The native knowledge bases the arms search: the natives and every cut's origins."""

        names = list(self.native)
        for cut in self.cuts:
            names.extend(origin for origin in cut.origins if origin not in names)
        return names

    @property
    def is_empty(self) -> bool:
        return not self.native and all(cut.is_empty for cut in self.cuts)

    def tag(self, context: Any, hit: dict[str, Any]) -> dict[str, Any] | None:
        """The hit labelled with the member that admits it, or None."""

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
    """Whether a read names a composed or task knowledge base (cheap when it does not)."""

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


# --- retrieval over a union (delegated to fluid_cut_views) ----------------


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


# --- listings over a cut (delegated to fluid_cut_views) --------------------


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
    """Resolve optional union/cut scope for ``services.assistant.answer``."""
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
