from __future__ import annotations

import functools
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any

from pheasant.persistence import cache_key
from pheasant.registry import kb_names
from pheasant.registry.kb_names import KB_ID, local_name, owner_of, qualify

__all__ = [
    "KB_ID",
    "bind",
    "binds_request",
    "bound",
    "current",
    "local_name",
    "owner_of",
    "qualify",
    "resolve",
    "scope",
    "sources_of",
]

_REQUESTED: ContextVar[str | None] = ContextVar("pheasant_requested_kb", default=None)
_CURRENT: ContextVar[str | None] = ContextVar("pheasant_current_kb", default=None)
_ACROSS: ContextVar[tuple[str, ...] | None] = ContextVar("pheasant_across_kbs", default=None)
_CAPABILITIES: ContextVar[frozenset[str]] = ContextVar("pheasant_capabilities", default=frozenset())
_ENDPOINT_BOUNDS: ContextVar[tuple[str, tuple[str, ...]] | None] = ContextVar(
    "pheasant_endpoint_bounds", default=None
)

_HOME: ContextVar[bool] = ContextVar("pheasant_composed_home", default=False)
_STORAGE: ContextVar[tuple[str, str] | None] = ContextVar("pheasant_composed_storage", default=None)
COMPOSED_STORAGE = "composed"


def bind_home(on: bool) -> Token:
    return _HOME.set(on)


def unbind_home(token: Token) -> None:
    _HOME.reset(token)


@contextmanager
def bind_endpoint_bounds(kind: str, knowledge_bases: tuple[str, ...]) -> Iterator[None]:
    token = _ENDPOINT_BOUNDS.set((kind, tuple(knowledge_bases)))
    try:
        yield
    finally:
        _ENDPOINT_BOUNDS.reset(token)


def endpoint_bounds() -> tuple[str, tuple[str, ...]] | None:
    return _ENDPOINT_BOUNDS.get()


def bind_capabilities(names: Any) -> Token:
    return _CAPABILITIES.set(frozenset(str(n).strip() for n in names or () if str(n).strip()))


def unbind_capabilities(token: Token) -> None:
    _CAPABILITIES.reset(token)


def capabilities() -> frozenset[str]:
    return _CAPABILITIES.get()


def has_capability(name: str) -> bool:
    return name in _CAPABILITIES.get()


NOTHING = "~none~"

CACHE_SECONDS = 2.0
_cache = kb_names.CACHE
_cache_lock = threading.Lock()


def bind(kb_id: str | None) -> Token:
    return _REQUESTED.set((kb_id or "").strip() or None)


def unbind(token: Token) -> None:
    _REQUESTED.reset(token)


@contextmanager
def bound(kb_id: str | None) -> Iterator[None]:
    token = bind(kb_id)
    try:
        yield
    finally:
        unbind(token)


@contextmanager
def bound_storage(kb_id: str | None, name: str | None = None) -> Iterator[None]:
    from pheasant.persistence import workspace_scope

    token = _STORAGE.set((kb_id, name or kb_id) if kb_id else None)
    try:
        with bound(kb_id), workspace_scope.bind_kb(kb_id or workspace_scope.current_kb()):
            yield
    finally:
        _STORAGE.reset(token)


@contextmanager
def beside_storage() -> Iterator[None]:
    from pheasant.persistence import workspace_scope

    name = storage_name()
    if name is None:
        yield
        return
    token = _STORAGE.set(None)
    try:
        with bound(name), workspace_scope.bind_kb(None):
            yield
    finally:
        _STORAGE.reset(token)


def storing() -> str | None:
    held = _STORAGE.get()
    return held[0] if held else None


def storage_name() -> str | None:
    held = _STORAGE.get()
    return held[1] if held else None


def names_storage(name: str) -> bool:
    return name in (_STORAGE.get() or ())


def is_storage(row: dict[str, Any] | None) -> bool:
    return row is not None and row.get("kind") == COMPOSED_STORAGE


@contextmanager
def bound_owner(state: Any, kb_id: str) -> Iterator[None]:
    held = is_storage(lifecycle_row(state, kb_id))
    with bound_storage(kb_id) if held else bound(kb_id):
        yield


def binds_request(fn: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(fn)
    def wrapper(context: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
        named = (getattr(request, "knowledge_base", None) or "").strip()
        if not named:
            return fn(context, request, *args, **kwargs)
        from pheasant.services import fluid_cut

        if fluid_cut.is_virtual(context, named):
            with bound(named):
                return fn(context, request, *args, **kwargs)
        with bound(context.knowledge_base(named)):
            return fn(context, request, *args, **kwargs)

    return wrapper


def requested() -> str | None:
    return _REQUESTED.get()


def across() -> tuple[str, ...] | None:
    return _ACROSS.get()


@contextmanager
def searching_across(knowledge_bases: tuple[str, ...] = ()) -> Iterator[None]:
    token = _ACROSS.set(tuple(knowledge_bases))
    try:
        yield
    finally:
        _ACROSS.reset(token)


@contextmanager
def unscoped_across() -> Iterator[None]:
    token = _ACROSS.set(None)
    try:
        yield
    finally:
        _ACROSS.reset(token)


def current(default: str | None = None) -> str | None:
    return _CURRENT.get() or default


def invalidate() -> None:
    with _cache_lock:
        kb_names.invalidate()


def _cached(state: Any, key: str, load: Any) -> Any:
    now = time.monotonic()
    slot = (cache_key.of(state), key)
    with _cache_lock:
        hit = _cache.get(slot)
        if hit is not None and now - hit[0] < CACHE_SECONDS:
            return hit[1]
    value = load()
    with _cache_lock:
        _cache[slot] = (now, value)
    return value


def lifecycle_row(state: Any, kb_id: str) -> dict[str, Any] | None:
    def load() -> dict[str, Any] | None:
        rows = state.rows("SELECT * FROM knowledge_base_lifecycle WHERE kb_id=?", (kb_id,))
        return dict(rows[0]) if rows else None

    return _cached(state, f"row:{kb_id}", load)


def _in_workspace(row: dict[str, Any]) -> bool:
    from pheasant.persistence import workspace_scope

    scope = workspace_scope.current()
    if scope == workspace_scope.ALL:
        return True
    owner = str(row.get("workspace_id") or workspace_scope.REGION.default_workspace)
    return scope == owner


def in_home_workspace() -> bool:
    return _in_workspace({})


def visible(row: dict[str, Any], state: Any = None, config: Any = None) -> bool:
    from pheasant.security.identity import current_identity
    from pheasant.services.local_account import TENANT, allowed_kbs

    identity = current_identity()
    kb_id = str(row.get("kb_id") or row.get("id") or "")
    if not _in_workspace(row):
        return False
    if identity is not None and identity.tenant_id == TENANT:
        configured = getattr(config, "knowledge_base_id", None)
        if state is None or (kb_id != configured and kb_id not in allowed_kbs(state)):
            return False
    if row.get("visibility") not in {"owner", "members", "private"}:
        return True
    from pheasant.security import workers
    from pheasant.security.authorization import allowed

    if identity is None:
        return workers.unattended()
    if allowed("security.manage"):
        return True
    principal = (identity.principal or "").lower()
    if principal and principal == str(row.get("owner") or "").lower():
        return True
    if row.get("visibility") != "members" or state is None or not principal:
        return False
    members = members_of(state, str(row.get("kb_id") or row.get("id") or ""))
    if principal in members:
        return True
    groups = {member for member in members if member.startswith("group:")}
    return bool(groups) and bool(groups & _caller_groups(state, config, identity.principal))


def _caller_groups(state: Any, config: Any, principal: str) -> set[str]:
    if config is None:
        return set()
    from pheasant.security.acl import expand_principal
    from pheasant.security.idp import fresh_idp_groups

    security = config.security
    identities = expand_principal(principal, None, security.groups) or set()
    identities |= fresh_idp_groups(state, principal, security.idp)
    return {name.lower() for name in identities if name.startswith("group:")}


def members_of(state: Any, kb_id: str) -> frozenset[str]:
    def load() -> frozenset[str]:
        found = state.rows(
            "SELECT email FROM access_grants WHERE kb_id=? AND kind='member'", (kb_id,)
        )
        return frozenset(str(row["email"]).lower() for row in found if row["email"])

    return _cached(state, f"members:{kb_id}", load)


def required(context: Any, requested_kb: str | None, what: str = "this") -> str:
    from pheasant.services.errors import KnowledgeBaseRequired

    if (requested_kb or "").strip() or _REQUESTED.get():
        return resolve(context, requested_kb)
    rows = context.state.rows(
        "SELECT * FROM knowledge_base_lifecycle WHERE status='active' ORDER BY kb_id"
    )
    others = [
        str(row["kb_id"])
        for row in map(dict, rows)
        if not is_storage(row) and visible(row, context.state, context.config)
    ]
    if others:
        raise KnowledgeBaseRequired(what, [context.config.knowledge_base_id, *others])
    return resolve(context)


def resolve(context: Any, requested_kb: str | None = None) -> str:
    from pheasant.services.errors import UnknownKnowledgeBase

    configured = context.config.knowledge_base_id
    name = (requested_kb or "").strip() or _REQUESTED.get() or configured
    if name == context.config.knowledge_base_alias:
        name = configured
    if name != configured and names_storage(name):
        name = str(storing())
        _CURRENT.set(name)
        return name
    if _HOME.get() and name != configured and name == _REQUESTED.get():
        from pheasant.services import fluid_cut

        if fluid_cut.is_virtual(context, name):
            name = fluid_cut.home(context, name)
    from pheasant.security.identity import current_identity
    from pheasant.services.local_account import TENANT, allowed_kbs

    identity = current_identity()
    if identity is not None and identity.tenant_id == TENANT and name != configured:
        from pheasant.services import fluid_cut

        if name not in allowed_kbs(context.state) and not fluid_cut.known_virtual_kb(
            context.state, name
        ):
            raise UnknownKnowledgeBase(name)
    if name != configured:
        row = lifecycle_row(context.state, name) if KB_ID.match(name) else None
        if row is None or is_storage(row):
            from pheasant.services import fluid_cut, served_links

            served_links.refuse(context, name)
            fluid_cut.refuse_native(context, name)
        if (
            row is None
            or is_storage(row)
            or row.get("status") in ("purged", "opening")
            or not visible(row, context.state, context.config)
        ):
            raise UnknownKnowledgeBase(name)
    _CURRENT.set(name)
    if name != configured:
        from pheasant.telemetry.interactions import annotate_current

        annotate_current("knowledge_base", name)
    return name


def sources_of(state: Any, kb_id: str, configured: str) -> list[str]:
    def load() -> list[str]:
        return kb_names.owned_source_names(state, kb_id, configured)

    return _cached(state, f"sources:{kb_id}", load)


def foreign_sources(state: Any, configured: str) -> list[str]:
    def load() -> list[str]:
        return kb_names.pooled_source_names(state, configured)

    return _cached(state, "foreign", load)


def owns(state: Any, kb_id: str, source_name: str, configured: str) -> bool:
    return owner_of(source_name, configured) == kb_id


def scope(
    state: Any,
    kb_id: str,
    configured: str,
    source_name: str | None,
    source_names: list[str] | None,
    exclude_sources: list[str] | None,
) -> tuple[str | None, list[str] | None, list[str] | None]:
    if state is None:
        return source_name, source_names, exclude_sources
    if kb_id == configured:
        foreign = foreign_sources(state, configured)
        if not foreign:
            return source_name, source_names, exclude_sources
        merged = list(dict.fromkeys([*(exclude_sources or []), *foreign]))
        return source_name, source_names, merged
    own = sources_of(state, kb_id, configured)
    if source_name:
        source_name = source_name if source_name in own else NOTHING
    if source_names:
        kept = [name for name in source_names if name in own]
        source_names = kept or [NOTHING]
    if not source_name and not source_names:
        if len(own) == 1:
            source_name = own[0]
        else:
            source_names = own or [NOTHING]
    return source_name, source_names, exclude_sources


def require_source(context: Any, kb_id: str, source_name: str) -> str:
    from pheasant.services.errors import SourceNotFound

    if not owns(context.state, kb_id, source_name, context.config.knowledge_base_id):
        raise SourceNotFound(source_name)
    return source_name


def artifact_clause(context: Any, kb_id: str, column: str = "a.source_id") -> tuple[str, list[Any]]:
    configured = context.config.knowledge_base_id
    if kb_id == configured:
        if not foreign_sources(context.state, configured):
            return "", []
        return (
            f" AND NOT EXISTS (SELECT 1 FROM sources ks JOIN knowledge_base_lifecycle kl "
            f"ON kl.kb_id = ks.knowledge_base_id WHERE ks.id = {column} "
            "AND ks.knowledge_base_id <> ?)",
            [configured],
        )
    return (
        f" AND {column} IN (SELECT ks.id FROM sources ks WHERE ks.knowledge_base_id = ?)",
        [kb_id],
    )


def visible_rows(context: Any, kb_id: str, rows: list[dict[str, Any]], key: str = "name") -> list:
    configured = context.config.knowledge_base_id
    if kb_id == configured and not foreign_sources(context.state, configured):
        return list(rows)
    return [row for row in rows if owner_of(str(row.get(key) or ""), configured) == kb_id]


def visible_hits(context: Any, kb_id: str, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from pheasant.search.criteria import source_of

    configured = context.config.knowledge_base_id
    if kb_id == configured and not foreign_sources(context.state, configured):
        return results
    return [hit for hit in results if owner_of(str(source_of(hit) or ""), configured) == kb_id]
