"""Which knowledge base a call is about, and what of the region that lets it see.

A region serves one configured knowledge base and any pooled ones created
while it runs (``services/knowledge_bases.py``). Every pooled knowledge base
shares the region's processes, database, queue, indexer and vectors; what
separates them is *scope*: a pooled knowledge base sees only its own sources,
and the configured one sees everything except the pooled ones'. That one
rule, applied where the source scope of a search, an answer and a listing is
already computed, is what keeps a question in one knowledge base from citing
another's documents.

The knowledge base is named three ways, in this order:

1. the operation's own ``knowledge_base`` argument (MCP passes it explicitly);
2. the request's: ``/k/<kb>/...`` or ``X-Pheasant-Knowledge-Base``, which the
   HTTP middleware binds here (:func:`bind`);
3. otherwise the configured knowledge base, so every caller written before
   pooled knowledge bases existed is answered exactly as before.

With no pooled knowledge base the configured one's scope adds no clause at
all, so a region that never creates one searches byte-identically.
"""

from __future__ import annotations

import functools
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any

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

#: The knowledge base the request named (``/k/<kb>`` or the header).
_REQUESTED: ContextVar[str | None] = ContextVar("pheasant_requested_kb", default=None)
#: The knowledge base the current operation resolved to (usage and spans).
_CURRENT: ContextVar[str | None] = ContextVar("pheasant_current_kb", default=None)
#: Knowledge bases a search with none named searches across (the MCP
#: workspace URL); an empty tuple is every one the caller can see.
_ACROSS: ContextVar[tuple[str, ...] | None] = ContextVar("pheasant_across_kbs", default=None)
#: Capabilities the client negotiated (``X-Pheasant-Capabilities``), such as
#: ``composition_v1``, which lets composed and task knowledge bases be named.
_CAPABILITIES: ContextVar[frozenset[str]] = ContextVar("pheasant_capabilities", default=frozenset())
#: MCP endpoint restriction bound by transport (``(kind, allowed_kbs)``).
_ENDPOINT_BOUNDS: ContextVar[tuple[str, tuple[str, ...]] | None] = ContextVar(
    "pheasant_endpoint_bounds", default=None
)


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


#: A placeholder source no knowledge base can own (``~`` twice is never a
#: qualified name), so an empty pooled knowledge base searches nothing rather
#: than everything.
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


def binds_request(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Run ``fn(context, request, ...)`` bound to the knowledge base the request names.

    Every setting read along the way (web research, live sources, answer
    reuse, artifact saving) is then that knowledge base's, whichever surface
    named it (``setting_scopes``). A request that names none runs exactly as
    before, under whatever binding its transport set.
    """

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
    """Let a search that names no knowledge base search across these."""

    token = _ACROSS.set(tuple(knowledge_bases))
    try:
        yield
    finally:
        _ACROSS.reset(token)


@contextmanager
def unscoped_across() -> Iterator[None]:
    """Temporarily clear ``_ACROSS`` so composition actor resolution stays stable."""

    token = _ACROSS.set(None)
    try:
        yield
    finally:
        _ACROSS.reset(token)


def current(default: str | None = None) -> str | None:
    return _CURRENT.get() or default


def invalidate() -> None:
    """Forget cached lookups: a knowledge base or a source just changed here."""

    with _cache_lock:
        kb_names.invalidate()


def _cached(state: Any, key: str, load: Any) -> Any:
    now = time.monotonic()
    slot = (id(state), key)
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


def visible(row: dict[str, Any], state: Any = None, config: Any = None) -> bool:
    """Whether the caller may see a pooled knowledge base at all.

    ``members`` admits its owner and its members (`services/kb_members.py`),
    read through the same short cache as the row. A member can be a group
    (``group:<name>``): anyone in it is admitted, by ``security.groups`` or by
    the identity provider's group sync (stale mapping admits nobody).
    """

    from pheasant.security.identity import current_identity
    from pheasant.services.local_account import TENANT, allowed_kbs

    identity = current_identity()
    kb_id = str(row.get("kb_id") or row.get("id") or "")
    if identity is not None and identity.tenant_id == TENANT:
        configured = getattr(config, "knowledge_base_id", None)
        if state is None or (kb_id != configured and kb_id not in allowed_kbs(state)):
            return False
    if row.get("visibility") not in {"owner", "members"}:
        return True
    from pheasant.security.authorization import allowed

    if identity is None or allowed("security.manage"):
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
    """The caller's ``group:`` identities, lower-cased; none without a config."""

    if config is None:
        return set()
    from pheasant.security.acl import expand_principal
    from pheasant.security.idp import fresh_idp_groups

    security = config.security
    identities = expand_principal(principal, None, security.groups) or set()
    identities |= fresh_idp_groups(state, principal, security.idp)
    return {name.lower() for name in identities if name.startswith("group:")}


def members_of(state: Any, kb_id: str) -> frozenset[str]:
    """A pooled knowledge base's members, lower-cased, cached like its row."""

    def load() -> frozenset[str]:
        found = state.rows(
            "SELECT email FROM access_grants WHERE kb_id=? AND kind='member'", (kb_id,)
        )
        return frozenset(str(row["email"]).lower() for row in found if row["email"])

    return _cached(state, f"members:{kb_id}", load)


def resolve(context: Any, requested_kb: str | None = None) -> str:
    """The knowledge base a call is about, refusing one this region does not serve."""

    from pheasant.services.errors import UnknownKnowledgeBase

    configured = context.config.knowledge_base_id
    name = (requested_kb or "").strip() or _REQUESTED.get() or configured
    if name == context.config.knowledge_base_alias:
        # The configured knowledge base by its label (``pheasant.display_name``).
        name = configured
    from pheasant.security.identity import current_identity
    from pheasant.services.local_account import TENANT, allowed_kbs

    identity = current_identity()
    if identity is not None and identity.tenant_id == TENANT and name != configured:
        if name not in allowed_kbs(context.state):
            raise UnknownKnowledgeBase(name)
    if name != configured:
        row = lifecycle_row(context.state, name) if KB_ID.match(name) else None
        if row is None:
            from pheasant.services import fluid_cut

            # A composed or task knowledge base is virtual: the operations that
            # can read one (search, ask, listings, graph) resolve it through
            # `fluid_cut` before they get here, so anything else is refused.
            fluid_cut.refuse_native(context, name)
        if (
            row is None
            or row.get("status") == "purged"
            or not visible(row, context.state, context.config)
        ):
            raise UnknownKnowledgeBase(name)
    _CURRENT.set(name)
    if name != configured:
        from pheasant.telemetry.interactions import annotate_current

        annotate_current("knowledge_base", name)
    return name


def sources_of(state: Any, kb_id: str, configured: str) -> list[str]:
    """Names of the sources ``kb_id`` owns, removed ones excluded."""

    def load() -> list[str]:
        return kb_names.owned_source_names(state, kb_id, configured)

    return _cached(state, f"sources:{kb_id}", load)


def foreign_sources(state: Any, configured: str) -> list[str]:
    """Every source a pooled knowledge base owns: what the configured one leaves out."""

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
    """A search's source scope, narrowed to what ``kb_id`` may see.

    The configured knowledge base drops every pooled one's sources (nothing
    at all when there are none). A pooled one keeps only its own: a source a
    caller named that it does not own matches nothing rather than being
    quietly widened, and with nothing named it is all of its own sources.
    """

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
    """``source_name``, refused as if it did not exist when another knowledge
    base owns it."""

    from pheasant.services.errors import SourceNotFound

    if not owns(context.state, kb_id, source_name, context.config.knowledge_base_id):
        raise SourceNotFound(source_name)
    return source_name


def artifact_clause(context: Any, kb_id: str, column: str = "a.source_id") -> tuple[str, list[Any]]:
    """An ``AND ...`` clause keeping ``artifacts`` rows to ``kb_id``'s sources.

    Empty for the configured knowledge base when no pooled one exists, so a
    listing on a region that never created one runs the statement it ran before.
    """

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
    """Source rows (or anything carrying a source name) ``kb_id`` owns."""

    configured = context.config.knowledge_base_id
    if kb_id == configured and not foreign_sources(context.state, configured):
        return list(rows)
    return [row for row in rows if owner_of(str(row.get(key) or ""), configured) == kb_id]


def visible_hits(context: Any, kb_id: str, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Hits the knowledge base may see, for a path that cannot scope its arms."""

    from pheasant.search.criteria import source_of

    configured = context.config.knowledge_base_id
    if kb_id == configured and not foreign_sources(context.state, configured):
        return results
    return [hit for hit in results if owner_of(str(source_of(hit) or ""), configured) == kb_id]
