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
from pheasant.services import ServiceContext, kb_scope

logger = logging.getLogger(__name__)

MAX_HEADINGS = 8
MAX_ENTITIES = 8
MAX_QUESTIONS = 5
MAX_CANDIDATES = 12
MAX_CHUNKS_READ = 2000
MAX_CHUNK_CHARACTERS = 4000
MAX_ENTITY_DOCUMENTS = 500
MAX_ENTITY_LABELS = 200
SUPPORTING_DOCUMENTS = 5
MIN_ANSWER_WORDS = 3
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


GUIDE_REVISION = "3"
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
_NUMBER_WORDS = frozenset(
    """zero one two three four five six seven eight nine ten eleven twelve
    first second third fourth fifth sixth seventh eighth ninth tenth""".split()
)
_ROMAN = re.compile(r"^[ivxlcdm]+$")
_NUMBERING = re.compile(r"^(?:\d+(?:\.\d+)*[.)]?|[a-z][.)])\s+")
_SYMBOL = re.compile(r"`|_|\w\.\w|\(\)|[a-z][A-Z]")


def _normalized(text: str) -> str:
    plain = _NUMBERING.sub("", text.strip().lower())
    return " ".join(re.sub(r"[^\w\s]", " ", plain).split())


def _content_words(text: str) -> list[str]:
    from pheasant.search.text_store import _STOPWORDS

    return [w for w in _normalized(text).split() if w not in _STOPWORDS]


def is_symbol(text: str) -> bool:
    return bool(_SYMBOL.search(text))


def askable(subject: str, *, entity: bool = False) -> bool:
    norm = _normalized(subject)
    if not norm or norm in GENERIC_HEADINGS:
        return False
    words = norm.split()
    if all(w in _NUMBER_WORDS or w.isdigit() or _ROMAN.match(w) for w in words):
        return False
    if is_symbol(subject):
        return True
    if entity:
        return not all(w in GENERIC_HEADINGS for w in words)
    return len(_content_words(subject)) >= 2


_PROCESS_SUFFIXES = ("ing", "tion", "sion", "ment", "back", "flow")
_PROCESS_LEADS = frozenset(
    "install upgrade configure deploy set migrate create run build monitor manage".split()
)


def phrase(subject: str) -> str:
    words = _normalized(subject).split()
    if not is_symbol(subject) and words and words[0] in _PROCESS_LEADS:
        return f"How do I {subject[:1].lower()}{subject[1:]}?"
    process = is_symbol(subject) or (bool(words) and words[-1].endswith(_PROCESS_SUFFIXES))
    return f"How does {subject} work?" if process else f"What is {subject}?"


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


def _says_something(heading: str, text: str) -> bool:
    body = [line for line in text.splitlines() if not _MARKDOWN_HEADING.match(line)]
    subject = set(_normalized(heading).split())
    words = {w for w in _content_words(" ".join(body)) if w not in subject}
    return len(words) >= MIN_ANSWER_WORDS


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


def _headings(
    context: ServiceContext, source_name: str, admitted: set[str] | None
) -> tuple[list[dict], set[str]]:
    rows = context.state.rows(
        "SELECT c.artifact_id, c.heading_path, left(c.text, ?) AS text, a.relative_path "
        "FROM chunks c JOIN artifacts a ON a.id = c.artifact_id WHERE c.source_id = ? "
        "ORDER BY c.artifact_id, c.chunk_index LIMIT ?",
        (MAX_CHUNK_CHARACTERS, source_name, MAX_CHUNKS_READ),
    )
    documents: dict[str, set[str]] = {}
    answered: set[str] = set()
    for row in rows:
        artifact = str(row["artifact_id"])
        if admitted is not None and artifact not in admitted:
            continue
        for heading in _chunk_headings(row):
            documents.setdefault(heading, set()).add(artifact)
            if heading not in answered and _says_something(heading, str(row["text"])):
                answered.add(heading)
    return _ranked(documents), answered


def _entities(
    context: ServiceContext, source_name: str, admitted: set[str] | None
) -> tuple[list[dict], set[str]]:
    if admitted is None:
        chosen = "SELECT id FROM artifacts WHERE source_id = ? ORDER BY id LIMIT ?"
        params: tuple[Any, ...] = (source_name, MAX_ENTITY_DOCUMENTS)
    else:
        chosen = "SELECT unnest(?::text[])"
        params = (sorted(admitted)[:MAX_ENTITY_DOCUMENTS],)
    rows = context.state.rows(
        "SELECT n.label, COUNT(DISTINCT e.source) AS documents, "
        f"(array_agg(DISTINCT e.source))[1:{SUPPORTING_DOCUMENTS}] AS supporting "
        "FROM graph_edges e "
        "JOIN graph_nodes n ON n.kb_id = e.kb_id AND n.node_id = e.target "
        f"WHERE e.kb_id = ? AND e.source = ANY(ARRAY({chosen})) AND e.type = 'mentions' "
        "AND n.type = 'entity' GROUP BY n.label "
        "ORDER BY COUNT(DISTINCT e.source) DESC, lower(n.label) LIMIT ?",
        (context.config.knowledge_base_id, *params, MAX_ENTITY_LABELS),
    )
    kept: list[dict[str, Any]] = []
    supporting: dict[str, list[str]] = {}
    for row in rows:
        label = str(row["label"] or "").strip()
        if 2 < len(label) <= 60 and not is_furniture_entity(label) and label not in supporting:
            kept.append({"entity": label, "documents": int(row["documents"])})
            supporting[label] = [str(document) for document in row["supporting"]]
        if len(kept) >= MAX_CANDIDATES:
            break
    return kept, _spelled(context, supporting)


def _spelled(context: ServiceContext, supporting: dict[str, list[str]]) -> set[str]:
    documents = sorted({document for held in supporting.values() for document in held})
    if not documents:
        return set()
    rows = context.state.rows(
        "SELECT wanted.label FROM unnest(?::text[]) AS wanted(label) WHERE EXISTS ("
        "SELECT 1 FROM chunks c WHERE c.artifact_id = ANY(?) "
        "AND strpos(lower(c.text), lower(wanted.label)) > 0)",
        (sorted(supporting), documents),
    )
    return {str(row["label"]) for row in rows}


def _questions(candidates: list[tuple[str, bool]], answered: set[str]) -> list[str]:
    kept: list[str] = []
    for subject, entity in candidates:
        if subject not in answered or not askable(subject, entity=entity):
            continue
        question = phrase(subject)
        if question not in kept:
            kept.append(question)
        if len(kept) >= MAX_QUESTIONS:
            break
    return kept


def _companion_questions(
    context: ServiceContext, source_name: str, admitted: set[str] | None
) -> list[str]:
    from pheasant.persistence import question_companions

    try:
        rows = context.state.rows(
            "SELECT id FROM artifacts WHERE source_id = ? ORDER BY id LIMIT ?",
            (source_name, MAX_CHUNKS_READ),
        )
        ids = [str(r["id"]) for r in rows if admitted is None or str(r["id"]) in admitted]
        current = question_companions.list_current(context.state, ids) if ids else {}
    except Exception:  # noqa: BLE001 - a guide never fails the page asking for it
        logger.debug("could not read question companions", exc_info=True)
        return []
    found: list[str] = []
    for artifact in ids:
        entry = current.get(artifact) or {}
        if entry.get("status") != "ready":
            continue
        for item in entry.get("questions") or []:
            text = str((item or {}).get("question") or "").strip()
            if text.endswith("?") and text not in found:
                found.append(text)
    return found


def _build(
    context: ServiceContext,
    source_name: str,
    generation: str,
    admitted: set[str] | None,
) -> dict[str, Any]:
    headings, answered = _headings(context, source_name, admitted)
    entities, spelled = _entities(context, source_name, admitted)
    heading_subjects = [(h["heading"], False) for h in headings]
    entity_subjects = [(e["entity"], True) for e in entities]
    subjects: list[tuple[str, bool]] = []
    for pair in zip(heading_subjects, entity_subjects, strict=False):
        subjects.extend(pair)
    shorter = min(len(heading_subjects), len(entity_subjects))
    subjects.extend(
        (heading_subjects if len(headings) > len(entities) else entity_subjects)[shorter:]
    )
    verified = _companion_questions(context, source_name, admitted)
    documents = len(admitted) if admitted is not None else _document_count(context, source_name)
    return {
        "source": source_name,
        "documents": documents,
        "generation": generation,
        "built_at": _now(),
        "model_written": False,
        "headings": headings[:MAX_HEADINGS],
        "entities": entities[:MAX_ENTITIES],
        "questions": (verified + _questions(subjects, answered | spelled))[:MAX_QUESTIONS],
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
        "questions": [],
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


def guide(
    context: ServiceContext,
    source_name: str,
    knowledge_base: str | None = None,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
) -> dict[str, Any]:
    kb_id = context.knowledge_base(knowledge_base)
    names = _visible(context, [source_name]) or {source_name: (_generation_of(0, None), "")}
    found, building = _available(context, kb_id, names, principal, principal_groups)
    fresh = _waited(building.get(source_name), BUILD_WAIT_SECONDS)
    return fresh or found.get(source_name) or _pending(source_name)


def starters(
    context: ServiceContext,
    knowledge_base: str | None = None,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
    limit: int = MAX_QUESTIONS,
) -> dict[str, Any]:
    from pheasant.security.authorization import require_permission, scoped_principal

    require_permission("knowledge.use")
    principal, principal_groups = scoped_principal(principal, principal_groups)
    kb_id = context.knowledge_base(knowledge_base)
    names = {
        name: held
        for name, held in _visible(context).items()
        if kb_scope.owns(context.state, kb_id, name, context.config.knowledge_base_id)
    }
    found, building = _available(context, kb_id, names, principal, principal_groups)
    if not any(held.get("questions") for held in found.values()):
        until = time.monotonic() + BUILD_WAIT_SECONDS
        for name, future in building.items():
            built = _waited(future, until - time.monotonic())
            if built is not None:
                found[name] = built
    per_source = [(name, found[name].get("questions") or []) for name in names if name in found]
    questions: list[dict[str, str]] = []
    depth = 0
    while len(questions) < limit and any(depth < len(q) for _, q in per_source):
        for name, asked in per_source:
            if depth < len(asked) and len(questions) < limit:
                questions.append({"question": asked[depth], "source": name})
        depth += 1
    return {
        "knowledge_base": kb_id,
        "questions": questions,
        "pending": sum(1 for name in building if name not in found),
    }


def next_questions(
    context: ServiceContext,
    kb_id: str,
    question: str,
    citations: list[dict[str, Any]],
    limit: int = 3,
) -> list[dict[str, str]]:
    asked = question.strip().lower()
    if context.config.security.acl_enforced:
        return _cited_questions(context, asked, citations, limit)
    names: list[str] = []
    for citation in citations:
        name = citation.get("source_id") or citation.get("source_name")
        if name and str(name) not in names:
            names.append(str(name))
    from pheasant.persistence import private_scope

    private = private_scope.private_sources(context.state, names)
    guides = _stored_guides(context, kb_id, [name for name in names if name not in private])
    picked: list[dict[str, str]] = []
    for name in names:
        stored = guides.get(name) or {}
        for text in stored.get("questions") or []:
            if text.strip().lower() != asked and all(p["question"] != text for p in picked):
                picked.append({"question": text, "source": name})
            if len(picked) >= limit:
                return picked
    return picked


MAX_CITED_DOCUMENTS = 8


def _cited_questions(
    context: ServiceContext, asked: str, citations: list[dict[str, Any]], limit: int
) -> list[dict[str, str]]:
    chunk_ids: list[str] = []
    artifact_ids: list[str] = []
    for citation in citations:
        chunk = citation.get("chunk_id")
        node = str(citation.get("node_id") or "")
        if chunk and str(chunk) not in chunk_ids:
            chunk_ids.append(str(chunk))
        elif node.startswith("file:") and node not in artifact_ids:
            artifact_ids.append(node)
    try:
        if chunk_ids:
            marks = ", ".join("?" for _ in chunk_ids)
            for row in context.state.rows(
                f"SELECT DISTINCT artifact_id FROM chunks WHERE id IN ({marks})", tuple(chunk_ids)
            ):
                if str(row["artifact_id"]) not in artifact_ids:
                    artifact_ids.append(str(row["artifact_id"]))
        artifact_ids = artifact_ids[:MAX_CITED_DOCUMENTS]
        if not artifact_ids:
            return []
        marks = ", ".join("?" for _ in artifact_ids)
        rows = context.state.rows(
            "SELECT c.artifact_id, c.source_id, c.heading_path, c.text, a.relative_path "
            f"FROM chunks c JOIN artifacts a ON a.id = c.artifact_id "
            f"WHERE c.artifact_id IN ({marks}) ORDER BY c.artifact_id, c.chunk_index LIMIT ?",
            (*artifact_ids, MAX_CHUNKS_READ),
        )
    except Exception:  # noqa: BLE001 - next questions never fail the answer
        logger.debug("could not read the cited documents' headings", exc_info=True)
        return []
    by_document: dict[str, list[tuple[str, str]]] = {a: [] for a in artifact_ids}
    for row in rows:
        artifact = str(row["artifact_id"])
        for heading in _chunk_headings(row):
            pair = (str(row["source_id"]), heading)
            if pair not in by_document[artifact]:
                by_document[artifact].append(pair)
    for artifact, headings in by_document.items():
        by_document[artifact] = sorted(
            (pair for pair in headings if askable(pair[1])), key=lambda pair: " " not in pair[1]
        )
    picked: list[dict[str, str]] = []
    depth = 0
    while len(picked) < limit and any(depth < len(h) for h in by_document.values()):
        for headings in by_document.values():
            if depth >= len(headings) or len(picked) >= limit:
                continue
            source, heading = headings[depth]
            text = phrase(heading)
            if (
                heading.lower() not in asked
                and text.strip().lower() != asked
                and all(p["question"] != text for p in picked)
            ):
                picked.append({"question": text, "source": source})
        depth += 1
    return picked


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
