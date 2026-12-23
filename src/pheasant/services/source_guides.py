from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import copy_context
from datetime import UTC, datetime
from typing import Any

from pheasant.graph.boilerplate import RULES_REVISION, is_furniture_entity
from pheasant.ingestion.taxonomy import PATH_SEPARATOR
from pheasant.registry.kb_names import owner_of
from pheasant.services import ServiceContext

logger = logging.getLogger(__name__)

MAX_HEADINGS = 8
MAX_ENTITIES = 8
MAX_CANDIDATES = 12
MAX_CHUNKS_READ = 2000
MAX_CHUNK_CHARACTERS = 4000
MAX_ENTITY_DOCUMENTS = 500
MAX_ENTITY_LABELS = 200
BUILD_WAIT_SECONDS = 2.0
MAX_PENDING_BUILDS = 64
MAX_CALLER_GUIDES = 512
CALLER_GUIDE_SECONDS = 300.0
_MARKDOWN_HEADING = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t#]*$", re.MULTILINE)
_HEADING_SUFFIXES = (".md", ".markdown", ".mdx", ".txt", ".ipynb")
_WORDS = re.compile(r"[^\W\d_]{2}")
_FURNITURE = frozenset(
    {
        "contents",
        "table of contents",
        "introduction",
        "overview",
        "summary",
        "references",
        "see also",
        "notes",
        "license",
        "changelog",
        "index",
        "appendix",
    }
)


GUIDE_REVISION = "4"
_GENERATION_PREFIX = f"{RULES_REVISION}.{GUIDE_REVISION}:"

GENERIC_HEADINGS = frozenset(
    {
        "related",
        "related links",
        "related topics",
        "related resources",
        "sources",
        "source",
        "example",
        "examples",
        "example usage",
        "usage",
        "details",
        "detail",
        "overview",
        "input",
        "inputs",
        "output",
        "outputs",
        "arguments",
        "argument",
        "attributes reference",
        "attribute reference",
        "argument reference",
        "see also",
        "references",
        "reference",
        "table of contents",
        "introduction",
        "summary",
        "notes",
        "note",
        "description",
        "parameters",
        "returns",
        "next steps",
        "getting started",
        "background",
        "prerequisites",
        "requirements",
        "faq",
        "faqs",
    }
)
_NUMBERING = re.compile(r"^(?:\d+(?:\.\d+)*[.)]?|[a-z][.)])\s+")


def _normalized(text: str) -> str:
    plain = _NUMBERING.sub("", text.strip().lower())
    return " ".join(re.sub(r"[^\w\s]", " ", plain).split())


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _generation_of(count: Any, newest: Any) -> str:
    digest = hashlib.sha256(f"{count}|{newest or ''}".encode()).hexdigest()[:16]
    return f"{_GENERATION_PREFIX}{digest}"


def _generation(context: ServiceContext, source_name: str) -> str:
    row = context.state.rows(
        "SELECT COUNT(*) AS n, MAX(last_indexed_at) AS newest FROM artifacts WHERE source_id = ?",
        (source_name,),
    )
    return _generation_of(row[0]["n"], row[0]["newest"]) if row else _generation_of(0, None)


def _admitted(
    context: ServiceContext, source_name: str, principal: str | None, groups: list[str] | None
) -> set[str] | None:
    from pheasant.services.inventory import reader

    admit = reader(context, principal, groups)
    if admit is None:
        return None
    rows = context.state.rows(
        "SELECT a.id, a.acl FROM artifacts a WHERE a.source_id = ?", (source_name,)
    )
    return {str(row["id"]) for row in admit(rows)}


def _heading_of(raw: str) -> str | None:
    heading = raw.strip().strip("#").strip()
    if not 2 < len(heading) <= 80 or heading.lower() in _FURNITURE:
        return None
    if _normalized(heading) in GENERIC_HEADINGS:
        return None
    if heading.endswith("?") or is_furniture_entity(heading):
        return None
    if not _WORDS.search(heading):
        return None
    letters = sum(ch.isalpha() for ch in heading)
    digits = sum(ch.isdigit() for ch in heading)
    if digits and digits * 10 >= (letters + digits) * 3:
        return None
    return heading


def _chunk_headings(row: Any) -> list[str]:
    found = [str(row["heading_path"] or "").split(PATH_SEPARATOR)[-1]]
    if str(row["relative_path"] or "").lower().endswith(_HEADING_SUFFIXES):
        found.extend(match.group(1) for match in _MARKDOWN_HEADING.finditer(str(row["text"])))
    return [h for h in (_heading_of(raw) for raw in found) if h is not None]


def _ranked(documents: dict[str, set[str]]) -> list[dict]:
    ranked = sorted(
        documents.items(),
        key=lambda item: (
            -len(item[1]),
            any(ch.isdigit() for ch in item[0]),
            item[0].lower(),
        ),
    )
    return [{"heading": h, "documents": len(d)} for h, d in ranked[:MAX_CANDIDATES]]


def _headings(context: ServiceContext, source_name: str, admitted: set[str] | None) -> list[dict]:
    rows = context.state.rows(
        "SELECT c.artifact_id, c.heading_path, left(c.text, ?) AS text, a.relative_path "
        "FROM chunks c JOIN artifacts a ON a.id = c.artifact_id WHERE c.source_id = ? "
        "ORDER BY c.artifact_id, c.chunk_index LIMIT ?",
        (MAX_CHUNK_CHARACTERS, source_name, MAX_CHUNKS_READ),
    )
    documents: dict[str, set[str]] = {}
    for row in rows:
        artifact = str(row["artifact_id"])
        if admitted is not None and artifact not in admitted:
            continue
        for heading in _chunk_headings(row):
            documents.setdefault(heading, set()).add(artifact)
    return _ranked(documents)


def _entities(context: ServiceContext, source_name: str, admitted: set[str] | None) -> list[dict]:
    if admitted is None:
        chosen = "SELECT id FROM artifacts WHERE source_id = ? ORDER BY id LIMIT ?"
        params: tuple[Any, ...] = (source_name, MAX_ENTITY_DOCUMENTS)
    else:
        chosen = "SELECT unnest(?::text[])"
        params = (sorted(admitted)[:MAX_ENTITY_DOCUMENTS],)
    rows = context.state.rows(
        "SELECT n.label, COUNT(DISTINCT e.source) AS documents "
        "FROM graph_edges e "
        "JOIN graph_nodes n ON n.kb_id = e.kb_id AND n.node_id = e.target "
        f"WHERE e.kb_id = ? AND e.source = ANY(ARRAY({chosen})) AND e.type = 'mentions' "
        "AND n.type = 'entity' GROUP BY n.label "
        "ORDER BY COUNT(DISTINCT e.source) DESC, lower(n.label) LIMIT ?",
        (context.config.knowledge_base_id, *params, MAX_ENTITY_LABELS),
    )
    kept: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        label = str(row["label"] or "").strip()
        if 2 < len(label) <= 60 and not is_furniture_entity(label) and label not in seen:
            kept.append({"entity": label, "documents": int(row["documents"])})
            seen.add(label)
        if len(kept) >= MAX_CANDIDATES:
            break
    return kept


def _build(
    context: ServiceContext,
    source_name: str,
    generation: str,
    admitted: set[str] | None,
) -> dict[str, Any]:
    headings = _headings(context, source_name, admitted)
    entities = _entities(context, source_name, admitted)
    documents = len(admitted) if admitted is not None else _document_count(context, source_name)
    return {
        "source": source_name,
        "documents": documents,
        "generation": generation,
        "built_at": _now(),
        "model_written": False,
        "headings": headings[:MAX_HEADINGS],
        "entities": entities[:MAX_ENTITIES],
    }


def _document_count(context: ServiceContext, source_name: str) -> int:
    row = context.state.rows(
        "SELECT COUNT(*) AS n FROM artifacts WHERE source_id = ?", (source_name,)
    )
    return int(row[0]["n"]) if row else 0


def _stored_guides(
    context: ServiceContext, kb_id: str, names: list[str]
) -> dict[str, dict[str, Any]]:
    if not names:
        return {}
    rows = context.state.rows(
        "SELECT source_name, generation, guide_json FROM source_guides "
        "WHERE kb_id = ? AND source_name = ANY(?)",
        (kb_id, list(names)),
    )
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not str(row["generation"]).startswith(_GENERATION_PREFIX):
            continue
        try:
            found[str(row["source_name"])] = json.loads(row["guide_json"])
        except (TypeError, ValueError):
            continue
    return found


def _stored(context: ServiceContext, kb_id: str, source_name: str) -> dict[str, Any] | None:
    return _stored_guides(context, kb_id, [source_name]).get(source_name)


_EXECUTOR: ThreadPoolExecutor | None = None
_BUILDING: dict[tuple[Any, ...], Future[dict[str, Any]]] = {}
_CALLER_GUIDES: OrderedDict[tuple[Any, ...], tuple[float, dict[str, Any]]] = OrderedDict()
_LOCK = threading.Lock()


def _in_background(
    key: tuple[Any, ...], build: Callable[[], dict[str, Any]]
) -> Future[dict[str, Any]] | None:
    global _EXECUTOR
    with _LOCK:
        running = _BUILDING.get(key)
        if running is not None:
            return running
        if len(_BUILDING) >= MAX_PENDING_BUILDS:
            return None
        if _EXECUTOR is None:
            _EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pheasant-guide")
        try:
            future = _EXECUTOR.submit(copy_context().run, _undeadlined, build)
        except RuntimeError:
            return None
        _BUILDING[key] = future

    def finished(done: Future[dict[str, Any]]) -> None:
        with _LOCK:
            _BUILDING.pop(key, None)
        if not done.cancelled() and done.exception() is not None:
            logger.warning("could not build the guide of %s: %s", key[2], done.exception())

    future.add_done_callback(finished)
    return future


def _undeadlined(build: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    from pheasant.request_budget import activate

    with activate(None):
        return build()


def _waited(future: Future[dict[str, Any]] | None, seconds: float) -> dict[str, Any] | None:
    if future is None:
        return None
    try:
        return future.result(timeout=max(0.0, seconds))
    except Exception:  # noqa: BLE001 - a guide never fails the page asking for it
        return None


def _pending(source_name: str) -> dict[str, Any]:
    return {
        "source": source_name,
        "documents": 0,
        "generation": None,
        "built_at": None,
        "model_written": False,
        "headings": [],
        "entities": [],
        "pending": True,
    }


def refresh(context: ServiceContext, source_name: str, kb_id: str) -> dict[str, Any]:
    generation = _generation(context, source_name)
    stored = _stored(context, kb_id, source_name)
    if stored is not None and stored.get("generation") == generation:
        return stored
    built = _build(context, source_name, generation, None)
    try:
        context.state.execute(
            "INSERT INTO source_guides (kb_id, source_name, generation, built_at, guide_json) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(kb_id, source_name) DO UPDATE SET "
            "generation = excluded.generation, built_at = excluded.built_at, "
            "guide_json = excluded.guide_json",
            (kb_id, source_name, generation, built["built_at"], json.dumps(built)),
        )
    except Exception:  # noqa: BLE001 - a read-only replica still answers with the guide
        logger.debug("could not store the guide of %s", source_name, exc_info=True)
    return built


def _visible(context: ServiceContext, names: list[str] | None = None) -> dict[str, tuple[str, str]]:
    where, params = "substr(source_id, 1, 2) <> '__'", ()
    if names is not None:
        where, params = "source_id = ANY(?)", (list(names),)
    rows = context.state.rows(
        "SELECT source_id, COUNT(*) AS n, MAX(last_indexed_at) AS newest, "
        "SUM(hashtextextended(id || '|' || coalesce(sha256, '') || '|' || coalesce(acl, ''), 0)) "
        f"AS digest FROM artifacts WHERE {where} GROUP BY source_id ORDER BY source_id",
        params,
    )
    return {
        str(row["source_id"]): (
            _generation_of(row["n"], row["newest"]),
            f"{row['n']}|{row['newest']}|{row['digest']}",
        )
        for row in rows
    }


def _caller_key(
    context: ServiceContext,
    kb_id: str,
    source_name: str,
    seen: str,
    principal: str | None,
    groups: list[str] | None,
) -> tuple[Any, ...]:
    from pheasant.persistence import cache_key, workspace_scope
    from pheasant.services.graph import _identities

    security = context.config.security
    identities = _identities(context, principal, groups) if security.acl_enforced else None
    return (
        cache_key.of(context.state),
        kb_id,
        source_name,
        seen,
        principal,
        workspace_scope.request_principal(),
        workspace_scope.current(),
        workspace_scope.is_system(),
        security.default_visibility,
        None if identities is None else tuple(sorted(identities)),
    )


def _held(key: tuple[Any, ...]) -> dict[str, Any] | None:
    with _LOCK:
        held = _CALLER_GUIDES.get(key)
        if held is None or held[0] < time.monotonic():
            _CALLER_GUIDES.pop(key, None)
            return None
        _CALLER_GUIDES.move_to_end(key)
        return held[1]


def _for_caller(
    context: ServiceContext,
    key: tuple[Any, ...],
    source_name: str,
    generation: str,
    principal: str | None,
    groups: list[str] | None,
) -> dict[str, Any]:
    admitted = _admitted(context, source_name, principal, groups)
    built = _build(context, source_name, generation, admitted)
    with _LOCK:
        _CALLER_GUIDES[key] = (time.monotonic() + CALLER_GUIDE_SECONDS, built)
        while len(_CALLER_GUIDES) > MAX_CALLER_GUIDES:
            _CALLER_GUIDES.popitem(last=False)
    return built


def _available(
    context: ServiceContext,
    kb_id: str,
    names: dict[str, tuple[str, str]],
    principal: str | None,
    groups: list[str] | None,
) -> tuple[dict[str, dict[str, Any]], dict[str, Future[dict[str, Any]] | None]]:
    from pheasant.persistence import cache_key, private_scope

    everyone = not context.config.security.acl_enforced
    private = private_scope.private_sources(context.state, list(names))
    shared = [name for name in names if everyone and name not in private]
    found = _stored_guides(context, kb_id, shared)
    building: dict[str, Future[dict[str, Any]] | None] = {}
    for name, (generation, seen) in names.items():
        if name in shared:
            held = found.get(name)
            if held is None or held.get("generation") != generation:
                building[name] = _in_background(
                    (cache_key.of(context.state), kb_id, name),
                    lambda source=name: refresh(context, source, kb_id),
                )
            continue
        key = _caller_key(context, kb_id, name, seen, principal, groups)
        held = _held(key)
        if held is not None:
            found[name] = held
        else:
            building[name] = _in_background(
                key,
                lambda k=key, source=name, g=generation: _for_caller(
                    context, k, source, g, principal, groups
                ),
            )
    return found, building


def _for_cut(
    context: ServiceContext,
    cut: Any,
    source_name: str,
    principal: str | None,
    groups: list[str] | None,
) -> dict[str, Any]:
    chosen = {
        str(doc["id"])
        for doc in cut.documents
        if any(str(p["source"]) == source_name for p in doc.get("permitted_paths") or [doc])
    }
    readable = _admitted(context, source_name, principal, groups)
    if readable is not None:
        chosen &= readable
    generation = _generation(context, source_name)
    material = "|".join([cut.kb_id, generation, *sorted(chosen)])
    key = _caller_key(
        context,
        cut.kb_id,
        source_name,
        hashlib.sha256(material.encode()).hexdigest(),
        principal,
        groups,
    )
    held = _held(key)
    if held is not None:
        return held
    built = _build(context, source_name, generation, chosen)
    with _LOCK:
        _CALLER_GUIDES[key] = (time.monotonic() + CALLER_GUIDE_SECONDS, built)
        while len(_CALLER_GUIDES) > MAX_CALLER_GUIDES:
            _CALLER_GUIDES.popitem(last=False)
    return built


def guide(
    context: ServiceContext,
    source_name: str,
    knowledge_base: str | None = None,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
) -> dict[str, Any]:
    from pheasant.services import fluid_cut_views

    kb_id, cut = fluid_cut_views.scope_of(context, knowledge_base)
    if cut is not None:
        return _for_cut(context, cut, source_name, principal, principal_groups)
    names = _visible(context, [source_name]) or {source_name: (_generation_of(0, None), "")}
    found, building = _available(context, kb_id, names, principal, principal_groups)
    fresh = _waited(building.get(source_name), BUILD_WAIT_SECONDS)
    return fresh or found.get(source_name) or _pending(source_name)


CONSUMER = "source_guides"


def consume(context: ServiceContext, changes: list[Any]) -> int:
    if context.config.security.acl_enforced:
        return 0
    from pheasant.persistence import private_scope
    from pheasant.services.artifacts import is_artifacts_source

    sources = {
        str(c.source_id)
        for c in changes
        if c.changed_content
        and c.source_id
        and not is_artifacts_source(c.source_id)
        and not str(c.source_id).startswith("__")
    }
    configured = context.config.knowledge_base_id
    for name in sorted(sources):
        try:
            if not private_scope.holds_private(context.state, name):
                refresh(context, name, owner_of(name, configured))
        except Exception:  # noqa: BLE001 - one source (an archived kb's) never stalls the feed
            logger.warning("could not rebuild the guide of %s", name, exc_info=True)
    return len(sources)


def register(feed: Any, context: ServiceContext) -> None:
    feed.register(CONSUMER, lambda changes: consume(context, changes))
