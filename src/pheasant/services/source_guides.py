from __future__ import annotations

import hashlib
import json
import logging
import re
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
MAX_CHUNKS_READ = 5000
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


def _generation(context: ServiceContext, source_name: str) -> str:
    row = context.state.rows(
        "SELECT COUNT(*) AS n, MAX(last_indexed_at) AS newest FROM artifacts WHERE source_id = ?",
        (source_name,),
    )
    count, newest = (row[0]["n"], row[0]["newest"]) if row else (0, None)
    digest = hashlib.sha256(f"{count}|{newest or ''}".encode()).hexdigest()[:16]
    return f"{_GENERATION_PREFIX}{digest}"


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
        "SELECT c.artifact_id, c.heading_path, c.text, a.relative_path FROM chunks c "
        "JOIN artifacts a ON a.id = c.artifact_id WHERE c.source_id = ? "
        "ORDER BY c.artifact_id, c.chunk_index LIMIT ?",
        (source_name, MAX_CHUNKS_READ),
    )
    documents: dict[str, set[str]] = {}
    for row in rows:
        artifact = str(row["artifact_id"])
        if admitted is not None and artifact not in admitted:
            continue
        for heading in _chunk_headings(row):
            documents.setdefault(heading, set()).add(artifact)
    return _ranked(documents)


def _entities(
    context: ServiceContext, kb_id: str, source_name: str, admitted: set[str] | None
) -> list[dict]:
    rows = context.state.rows(
        "SELECT e.source AS document, n.label FROM graph_edges e "
        "JOIN graph_nodes n ON n.kb_id = e.kb_id AND n.node_id = e.target "
        "WHERE e.kb_id = ? AND e.source_id = ? AND e.type = 'mentions' AND n.type = 'entity'",
        (context.config.knowledge_base_id, source_name),
    )
    documents: dict[str, set[str]] = {}
    for row in rows:
        if admitted is not None and str(row["document"]) not in admitted:
            continue
        label = str(row["label"] or "").strip()
        if 2 < len(label) <= 60 and not is_furniture_entity(label):
            documents.setdefault(label, set()).add(str(row["document"]))
    ranked = sorted(documents.items(), key=lambda item: (-len(item[1]), item[0].lower()))
    return [{"entity": e, "documents": len(d)} for e, d in ranked[:MAX_CANDIDATES]]


def _questions(
    context: ServiceContext,
    kb_id: str,
    source_name: str,
    candidates: list[tuple[str, bool]],
    principal: str | None,
    groups: list[str] | None,
) -> list[str]:
    from pheasant.services import retrieval

    kept: list[str] = []
    for subject, _entity in [c for c in candidates if askable(c[0], entity=c[1])][:MAX_CANDIDATES]:
        question = phrase(subject)
        try:
            found = retrieval.search(
                context,
                retrieval.SearchRequest(
                    query=subject,
                    source_name=source_name,
                    knowledge_base=kb_id,
                    max_results=3,
                    principal=principal,
                    principal_groups=groups,
                ),
            )
        except Exception:  # noqa: BLE001 - a guide never fails the page asking for it
            continue
        if found.get("results") and question not in kept:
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
    kb_id: str,
    source_name: str,
    generation: str,
    admitted: set[str] | None,
    principal: str | None,
    groups: list[str] | None,
) -> dict[str, Any]:
    headings = _headings(context, source_name, admitted)
    entities = _entities(context, kb_id, source_name, admitted)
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
        "questions": (
            verified + _questions(context, kb_id, source_name, subjects, principal, groups)
        )[:MAX_QUESTIONS],
    }


def _document_count(context: ServiceContext, source_name: str) -> int:
    row = context.state.rows(
        "SELECT COUNT(*) AS n FROM artifacts WHERE source_id = ?", (source_name,)
    )
    return int(row[0]["n"]) if row else 0


def _stored(context: ServiceContext, kb_id: str, source_name: str) -> dict[str, Any] | None:
    rows = context.state.rows(
        "SELECT generation, guide_json FROM source_guides WHERE kb_id = ? AND source_name = ?",
        (kb_id, source_name),
    )
    if not rows or not str(rows[0]["generation"]).startswith(_GENERATION_PREFIX):
        return None
    try:
        return json.loads(rows[0]["guide_json"])
    except (TypeError, ValueError):
        return None


def guide(
    context: ServiceContext,
    source_name: str,
    knowledge_base: str | None = None,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
) -> dict[str, Any]:
    kb_id = context.knowledge_base(knowledge_base)
    generation = _generation(context, source_name)
    admitted = _admitted(context, source_name, principal, principal_groups)
    from pheasant.persistence import private_scope

    if admitted is None and private_scope.holds_private(context.state, source_name):
        return _build(context, kb_id, source_name, generation, None, principal, principal_groups)
    if admitted is not None:
        return _build(
            context, kb_id, source_name, generation, admitted, principal, principal_groups
        )
    stored = _stored(context, kb_id, source_name)
    if stored is not None and stored.get("generation") == generation:
        return stored
    built = _build(context, kb_id, source_name, generation, None, principal, principal_groups)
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


def _sources(context: ServiceContext) -> list[str]:
    rows = context.state.rows(
        "SELECT DISTINCT a.source_id FROM artifacts a "
        "WHERE substr(a.source_id, 1, 2) <> '__' ORDER BY a.source_id"
    )
    return [str(row["source_id"]) for row in rows]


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
    per_source = [
        (name, guide(context, name, kb_id, principal, principal_groups).get("questions") or [])
        for name in _sources(context)
        if kb_scope.owns(context.state, kb_id, name, context.config.knowledge_base_id)
    ]
    questions: list[dict[str, str]] = []
    depth = 0
    while len(questions) < limit and any(depth < len(q) for _, q in per_source):
        for name, asked in per_source:
            if depth < len(asked) and len(questions) < limit:
                questions.append({"question": asked[depth], "source": name})
        depth += 1
    return {"knowledge_base": kb_id, "questions": questions}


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
    picked: list[dict[str, str]] = []
    for name in names:
        stored = _stored(context, kb_id, name) or {}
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
            guide(context, name, owner_of(name, configured))
        except Exception:  # noqa: BLE001 - one source (an archived kb's) never stalls the feed
            logger.warning("could not rebuild the guide of %s", name, exc_info=True)
    return len(sources)


def register(feed: Any, context: ServiceContext) -> None:
    feed.register(CONSUMER, lambda changes: consume(context, changes))
