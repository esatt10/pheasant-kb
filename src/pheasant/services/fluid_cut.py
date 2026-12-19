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
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any

from pheasant.registry.kb_names import KB_ID

CAPABILITY = "composition_v1"
TASK_PREFIX = "task--"
#: The most knowledge bases, native and composed, one union may name.
MAX_UNION = 50
#: Hits asked of the arms per hit returned, before the cut filters them.
OVERFETCH = 4
MAX_FETCH = 100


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


# --- retrieval over a union ------------------------------------------------


class CutSearcher:
    """A searcher that answers only from a union's members.

    Wraps the region's hybrid searcher: the arms are scoped to the sources the
    union spans, over-fetched, and every hit kept is one a member admits,
    tagged with that member. A composed member the arms under-serve is filled
    from an exact lexical pass over its own revisions.
    """

    def __init__(self, inner: Any, context: Any, union: Union) -> None:
        self._inner = inner
        self._context = context
        self._union = union

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def search_context(
        self,
        knowledge_base: str,
        query: str,
        mode: str = "hybrid",
        max_results: int = 10,
        source_name: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        context, union = self._context, self._union
        limit = max(1, int(max_results or 10))
        if union.is_empty:
            return {
                "results": [],
                "query": query,
                "mode": mode,
                "workspace_scope": union.describe(),
            }
        kwargs.pop("source_names", None)
        kwargs.pop("exclude_sources", None)
        scope = _source_scope(context, union)
        payload: dict[str, Any] = {"results": []}
        if scope is not None:
            source_name_, source_names, excluded = scope
            payload = dict(
                self._inner.search_context(
                    context.config.knowledge_base_id,
                    query,
                    mode,
                    min(MAX_FETCH, limit * OVERFETCH),
                    source_name_,
                    **kwargs,
                    **({"source_names": source_names} if source_names else {}),
                    **({"exclude_sources": excluded} if excluded else {}),
                )
            )
        kept = []
        for hit in payload.get("results") or []:
            tagged = union.tag(context, hit)
            if tagged is not None:
                kept.append(tagged)
        kept = _fill(context, union, query, kept, limit)
        payload["results"] = kept[:limit] if len(union.names) == 1 else _share(kept, union, limit)
        payload["workspace_scope"] = union.describe()
        return payload


def _share(results: list[dict[str, Any]], union: Union, limit: int) -> list[dict[str, Any]]:
    from pheasant.services import workspace_search

    per_kb = max(1, -(-limit // max(1, len(union.names))))
    return workspace_search.share(results, limit, per_kb)


def _source_scope(context: Any, union: Union) -> tuple | None:
    """``(source_name, source_names, exclude_sources)`` covering the union's sources."""

    from pheasant.services import workspace_search

    names = union.retrieval_names
    if not names:
        return None
    if not union.native:
        sources = sorted({s for cut in union.cuts for s in cut.allowed_sources})
        if not sources:
            return None
        from pheasant.search.criteria import scoped_sources

        one, several = scoped_sources(None, sources)
        return one, several, None
    asked = SimpleNamespace(
        source_name=None, source_names=None, exclude_sources=None, artifacts=None
    )
    return workspace_search._scope(context, names, asked)


def _fill(
    context: Any, union: Union, query: str, kept: list[dict[str, Any]], limit: int
) -> list[dict[str, Any]]:
    """Top up each composed member the arms under-served from its own revisions."""

    if not union.cuts or not (query or "").strip():
        return kept
    per_kb = max(1, -(-limit // max(1, len(union.names))))
    seen = {(h.get("knowledge_base"), _chunk_key(h)) for h in kept}
    for cut in union.cuts:
        have = sum(1 for h in kept if h.get("knowledge_base") == cut.kb_id)
        if cut.is_empty or have >= per_kb:
            continue
        for row in exact_rows(context, cut, query, per_kb * 2):
            hit = _row_hit(cut, row)
            key = (cut.kb_id, _chunk_key(hit))
            if key in seen:
                continue
            seen.add(key)
            kept.append(hit)
            have += 1
            if have >= per_kb:
                break
    return kept


def _chunk_key(hit: dict[str, Any]) -> str:
    return str(hit.get("chunk_id") or hit.get("node_id") or hit.get("id") or "")


def exact_rows(context: Any, cut: ResolvedCut, query: str, limit: int) -> list[dict[str, Any]]:
    """Lexical matches over exactly the cut's revisions (any word of the question)."""

    keys = sorted(
        (str(d["id"]), str(p["source"]), str(p["path"]), str(p.get("sha256") or ""))
        for d in cut.documents
        for p in d.get("permitted_paths") or [d]
    )
    if not keys:
        return []
    words = [w for w in "".join(c if c.isalnum() else " " for c in query.lower()).split()]
    words = [w for w in words if len(w) > 2][:16]
    if not words:
        return []
    return [
        dict(r)
        for r in context.state.rows(
            "WITH allowed AS (SELECT * FROM unnest(?::text[],?::text[],?::text[],?::text[])"
            " AS m(id,source,path,digest)), q AS (SELECT to_tsquery('simple', ?) AS query)"
            " SELECT f.chunk_id,f.artifact_id,f.source_id,a.relative_path,a.sha256,"
            " f.text,f.heading_path,ts_rank_cd(f.search_vector,q.query) AS score"
            " FROM allowed m JOIN artifacts a ON a.id=m.id AND a.source_id=m.source"
            " AND a.relative_path=m.path AND a.sha256=m.digest"
            " JOIN chunks_fts f ON f.artifact_id=a.id AND f.source_id=a.source_id"
            " CROSS JOIN q WHERE f.search_vector @@ q.query"
            " ORDER BY score DESC,f.chunk_id LIMIT ?",
            (
                [k[0] for k in keys],
                [k[1] for k in keys],
                [k[2] for k in keys],
                [k[3] for k in keys],
                " | ".join(words),
                int(limit),
            ),
        )
    ]


def _row_hit(cut: ResolvedCut, row: dict[str, Any]) -> dict[str, Any]:
    doc = cut.document_for(str(row["source_id"]), str(row["relative_path"])) or {}
    return {
        "kind": "chunk",
        "node_id": row["chunk_id"],
        "chunk_id": row["chunk_id"],
        "artifact_id": row["artifact_id"],
        "text": row["text"],
        "snippet": str(row["text"] or "")[:400],
        "heading_path": row.get("heading_path"),
        "score": float(row.get("score") or 0.0),
        "relative_path": row["relative_path"],
        "provenance": {
            "source_id": row["source_id"],
            "relative_path": row["relative_path"],
            "sha256": row["sha256"],
        },
        "retrieved_by": ["composition_exact"],
        "knowledge_base": cut.kb_id,
        "origin": doc.get("origin"),
        "permitted_paths": doc.get("permitted_paths") or [],
    }


def search(context: Any, request: Any) -> dict[str, Any]:
    """`retrieval.search` for a request naming a composed or task knowledge base."""

    from pheasant.services import retrieval

    union = union_for(
        context,
        request.knowledge_base,
        request.knowledge_bases,
        bool(getattr(request, "composition_v1", False)),
    )
    if union.is_empty:
        payload: dict[str, Any] = {
            "query": request.query,
            "results": [],
            "knowledge_base": None,
        }
    else:
        scoped = replace(context, searcher=CutSearcher(context.searcher, context, union))
        asked = replace(
            request,
            knowledge_base=context.config.knowledge_base_id,
            knowledge_bases=None,
            source_name=None,
            source_names=None,
            exclude_sources=None,
            artifacts=None,
            live="exclude",
            expand=retrieval.parse_expansion(request.expand),
            snapshot_id=None,
            visible_after=None,
        )
        with _unbound():
            payload = retrieval._search(
                scoped,
                replace(asked, expand=None),
                context.config.knowledge_base_id,
                None,
            )
        payload = dict(payload)
        payload.pop("workspace_scope", None)
    verify_union(context, union)
    single = union.names[0] if len(union.names) == 1 else None
    payload["knowledge_base"] = single
    payload["workspace"] = {
        **union.describe(),
        "counts": {
            name: sum(1 for h in payload.get("results") or [] if h.get("knowledge_base") == name)
            for name in union.names
        },
    }
    return payload


def search_batch(context: Any, request: Any, queries: tuple[str, ...]) -> dict[str, Any]:
    import time

    from pheasant.services import retrieval

    started = time.perf_counter()
    criteria = request.criteria
    answered: dict[str, dict[str, Any]] = {}
    for query in queries:
        if query not in answered:
            answered[query] = search(context, replace(criteria, query=query, expand=None))
    searches = [answered[q] for q in queries]
    merged = retrieval._merge_batch(searches)
    payload: dict[str, Any] = {
        "knowledge_base": searches[0].get("knowledge_base") if searches else None,
        "queries": list(queries),
        "results": merged,
        "counts": {
            "queries": len(queries),
            "distinct_queries": len(answered),
            "results": len(merged),
        },
        "workspace": searches[0].get("workspace") if searches else None,
        "elapsed_ms": (time.perf_counter() - started) * 1000.0,
    }
    if request.per_query:
        payload["searches"] = [{"query": q, **searches[i]} for i, q in enumerate(queries)]
    return payload


# --- listings over a cut ---------------------------------------------------


def documents(context: Any, cut: ResolvedCut, request: Any) -> dict[str, Any]:
    """`inventory.documents` over exactly the cut's documents."""

    from pheasant.services import inventory
    from pheasant.services.errors import InvalidRequest, SourceNotFound

    if request.order not in inventory.ORDERS:
        raise InvalidRequest(
            f"order must be one of {', '.join(inventory.ORDERS)}; got {request.order!r}"
        )
    limit = max(1, min(int(request.limit), inventory.MAX_DOCUMENTS))
    offset = max(0, int(request.offset))
    if request.source_name and request.source_name not in cut.allowed_sources:
        raise SourceNotFound(request.source_name)
    rows = _artifact_rows(context, cut)
    extensions = inventory.normalize_extensions(request.extensions)
    needle = (request.path_contains or "").strip().lower()
    kept = [
        r
        for r in rows
        if (not request.source_name or r["source_id"] == request.source_name)
        and (not extensions or any(str(r["relative_path"]).lower().endswith(e) for e in extensions))
        and (not needle or needle in str(r["relative_path"]).lower())
    ]
    if request.order == "path":
        kept.sort(key=lambda r: (str(r["source_id"]), str(r["relative_path"])))
    else:
        kept.sort(key=lambda r: str(r.get("last_indexed_at") or ""), reverse=True)
    page = kept[offset : offset + limit]
    listed = []
    for row in page:
        entry = inventory.document_row(row)
        doc = cut.document_for(str(row["source_id"]), str(row["relative_path"])) or {}
        entry["origin"] = doc.get("origin")
        listed.append(entry)
    return {
        "knowledge_base": cut.kb_id,
        "documents": listed,
        "total": len(kept),
        "pagination": {
            "limit": limit,
            "offset": offset,
            "returned": len(listed),
            "has_more": offset + len(listed) < len(kept),
        },
        "filters": {
            "source_name": request.source_name,
            "extensions": extensions,
            "path_contains": needle or None,
            "order": request.order,
        },
        "workspace_scope": cut.describe(),
    }


def overview(context: Any, cut: ResolvedCut) -> dict[str, Any]:
    """`inventory.overview` over exactly the cut's documents."""

    from collections import Counter

    from pheasant.services import inventory

    rows = _artifact_rows(context, cut)
    per_source: Counter[str] = Counter()
    size: Counter[str] = Counter()
    latest: dict[str, str] = {}
    extensions: Counter[str] = Counter()
    for row in rows:
        source = str(row["source_id"])
        per_source[source] += 1
        size[source] += int(row.get("size_bytes") or 0)
        indexed = row.get("last_indexed_at")
        if indexed and str(indexed) > latest.get(source, ""):
            latest[source] = str(indexed)
        extensions[inventory.extension_of(row["relative_path"])] += 1
    common = sorted(extensions.items(), key=lambda item: (-item[1], item[0]))
    return {
        "knowledge_base": cut.kb_id,
        "name": cut.kb_id,
        "description": "Composed knowledge base: a saved selection over "
        + ", ".join(cut.origins or ("no origins",)),
        "sources": [
            {
                "name": name,
                "type": None,
                "enabled": True,
                "status": "referenced",
                "health_percent": None,
                "last_indexed_at": latest.get(name),
                "documents": count,
                "size_bytes": size.get(name, 0),
            }
            for name, count in sorted(per_source.items())
        ],
        "totals": {
            "sources": len(per_source),
            "documents": len(rows),
            "size_bytes": sum(size.values()),
        },
        "by_extension": [{"extension": e, "documents": n} for e, n in common],
        "last_indexed_at": max(latest.values(), default=None),
        "workspace_scope": cut.describe(),
    }


def _artifact_rows(context: Any, cut: ResolvedCut) -> list[dict[str, Any]]:
    ids = sorted(cut.allowed_artifacts)
    if not ids:
        return []
    rows = context.state.rows(
        "SELECT a.id, a.source_id, a.relative_path, a.type, a.size_bytes, a.last_indexed_at, "
        "a.sha256 FROM artifacts a WHERE a.id = ANY(?::text[])",
        (ids,),
    )
    return [dict(r) for r in rows if cut.document_for(str(r["source_id"]), str(r["relative_path"]))]


def cut_for(context: Any, knowledge_base: str | None) -> ResolvedCut | None:
    """The cut a listing or graph view addresses, or None for a native knowledge base."""

    if not involves_virtual(context, knowledge_base, None):
        return None
    from pheasant.services import kb_scope

    return resolve(context, (knowledge_base or "").strip() or kb_scope.requested() or "")
