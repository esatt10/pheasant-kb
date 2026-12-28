from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pheasant.assistant.corrected import page_of
from pheasant.persistence import document_uses as store
from pheasant.security.authorization import allowed, require_permission
from pheasant.security.identity import current_identity
from pheasant.services import ServiceContext, kb_scope
from pheasant.services.errors import DocumentNotFound, InvalidRequest

logger = logging.getLogger(__name__)

MOST_DAYS = 366
SORTS = ("cited", "found", "opened", "last_used", "unused")
_QUIET = frozenset({"internal", "indexing", "evaluation", "tuning"})
_NOT_HERE = frozenset({"correction", "live", "served", "web"})
_SUMS = "SUM(u.found) AS found, SUM(u.cited) AS cited, SUM(u.opened) AS opened"
_LATEST = (
    "MAX(u.last_found_at) AS last_found_at, MAX(u.last_cited_at) AS last_cited_at, "
    "MAX(u.last_opened_at) AS last_opened_at"
)


def _surface() -> str:
    from pheasant.telemetry.usage import current_channel

    return current_channel() or "api"


def _person() -> str | None:
    identity = current_identity()
    return identity.principal if identity is not None and identity.principal else None


def _question(context: ServiceContext, text: str | None) -> str | None:
    from pheasant.federation.audit import keeps_text

    return text[:500] if text and keeps_text(context.config) else None


def _log(
    context: ServiceContext,
    kb_id: str,
    kind: str,
    pages: Iterable[dict[str, Any]],
    *,
    question: str | None = None,
    run_id: str | None = None,
) -> None:
    surface = _surface()
    if surface in _QUIET:
        return
    try:
        held: dict[tuple[str, str], store.Use] = {}
        words, person, at = _question(context, question), _person(), store.now()
        for rank, page in enumerate(pages, start=1):
            source, path = page_of(page)
            if not source or not path or page.get("origin") in _NOT_HERE:
                continue
            before = held.get((source, path))
            cited = int(bool(page.get("used")) or bool(before and before.cited))
            artifact = page.get("artifact_id")
            node = str(page.get("node_id") or "")
            held[(source, path)] = store.Use(
                kb_id,
                source,
                path,
                str(artifact) if artifact else (node if node.startswith("file:") else None),
                kind,
                cited,
                before.rank if before else rank,
                run_id,
                words,
                person,
                surface,
                at,
            )
        if held:
            store.WRITER.add(context.state, list(held.values()))
    except Exception:
        logger.warning("could not note which documents were used", exc_info=True)


def found(
    context: ServiceContext, kb_id: str, question: str, results: list[dict[str, Any]]
) -> None:
    _log(context, kb_id, store.SEARCH, results, question=question)


def answered(context: ServiceContext, kb_id: str, payload: dict[str, Any], run_id: Any) -> None:
    _log(
        context,
        kb_id,
        store.ANSWER,
        payload.get("citations") or [],
        question=payload.get("question"),
        run_id=str(run_id) if run_id else None,
    )


def opened(context: ServiceContext, kb_id: str, source: str, path: str, artifact_id: str) -> None:
    page = {"source_id": source, "relative_path": path, "artifact_id": artifact_id}
    _log(context, kb_id, store.OPENED, [page])


@dataclass(frozen=True)
class UseQuery:
    source_name: str | None = None
    path: str | None = None
    days: int = 30
    sort: str = "cited"
    limit: int = 50
    offset: int = 0
    knowledge_base: str | None = None
    principal: str | None = None
    principal_groups: list[str] | None = None


def _counts(row: Any) -> dict[str, Any]:
    stamps = {key: row[key] for key in ("last_found_at", "last_cited_at", "last_opened_at")}
    return {
        "found": int(row["found"] or 0),
        "cited": int(row["cited"] or 0),
        "opened": int(row["opened"] or 0),
        **stamps,
        "last_used_at": max((at for at in stamps.values() if at), default=None),
    }


def _since(days: int) -> str:
    if not 1 <= int(days) <= MOST_DAYS:
        raise InvalidRequest(f"days is 1 to {MOST_DAYS}")
    return (datetime.now(UTC) - timedelta(days=int(days) - 1)).date().isoformat()


def _trend(context: ServiceContext, where: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    return [
        {
            "day": row["day"],
            **{name: int(row[name] or 0) for name in ("found", "cited", "opened")},
        }
        for row in context.state.rows(
            f"SELECT u.day AS day, {_SUMS} FROM document_use_daily u WHERE {where} "
            "GROUP BY u.day ORDER BY u.day",
            params,
        )
    ]


def usage(context: ServiceContext, query: UseQuery) -> dict[str, Any]:
    require_permission("knowledge.use")
    if query.sort not in SORTS:
        raise InvalidRequest(f"sort is one of {', '.join(SORTS)}")
    if query.path and not query.source_name:
        raise InvalidRequest("name the source of that document: source_name is required")
    since = _since(query.days)
    kb_id = context.knowledge_base(query.knowledge_base)
    store.WRITER.flush()
    with kb_scope.bound(kb_id):
        if query.source_name:
            kb_scope.require_source(context, kb_id, query.source_name)
        shown = {"knowledge_base": kb_id, "days": int(query.days), "since": since}
        if query.path:
            return {**shown, **_document(context, kb_id, query, since)}
        if query.source_name:
            return {**shown, **_documents(context, kb_id, query, since)}
        return {**shown, **_sources(context, kb_id, query, since)}


def _order(rows: list[dict[str, Any]], sort: str) -> list[dict[str, Any]]:
    if sort == "unused":
        return sorted(rows, key=lambda row: (row["cited"], row["found"], row["name"]))
    key = "last_used_at" if sort == "last_used" else sort
    empty = "" if sort == "last_used" else 0
    rows = sorted(rows, key=lambda row: row["name"])
    return sorted(rows, key=lambda row: row[key] or empty, reverse=True)


def _nothing() -> dict[str, Any]:
    keys = ("last_found_at", "last_cited_at", "last_opened_at", "last_used_at")
    return {"found": 0, "cited": 0, "opened": 0, **dict.fromkeys(keys)}


def _sources(context: ServiceContext, kb_id: str, query: UseQuery, since: str) -> dict[str, Any]:
    names = kb_scope.sources_of(context.state, kb_id, context.config.knowledge_base_id)
    held = {
        str(row["source_id"]): {**_counts(row), "documents_used": int(row["documents"])}
        for row in context.state.rows(
            f"SELECT u.source_id AS source_id, {_SUMS}, {_LATEST}, "
            "COUNT(DISTINCT u.relative_path) FILTER (WHERE u.found > 0 OR u.cited > 0) "
            "AS documents FROM document_use_daily u WHERE u.kb_id=? AND u.day>=? "
            "GROUP BY u.source_id",
            (kb_id, since),
        )
    }
    totals = {
        str(row["source_id"]): int(row["n"])
        for row in context.state.rows(
            "SELECT source_id, COUNT(*) AS n FROM artifacts GROUP BY source_id"
        )
    }
    rows = [
        {
            "name": name,
            "documents": totals.get(name, 0),
            "documents_used": 0,
            **_nothing(),
            **held.get(name, {}),
        }
        for name in names
        if not name.startswith("__")
    ]
    return {
        "sources": _order(rows, query.sort),
        "total": {
            name: sum(row[name] for row in rows)
            for name in ("found", "cited", "opened", "documents", "documents_used")
        },
        "trend": _trend(context, "u.kb_id=? AND u.day>=?", (kb_id, since)),
    }


def _documents(context: ServiceContext, kb_id: str, query: UseQuery, since: str) -> dict[str, Any]:
    from pheasant.services import scope

    source = str(query.source_name)
    held = {
        str(row["path"]): _counts(row)
        for row in context.state.rows(
            f"SELECT u.relative_path AS path, {_SUMS}, {_LATEST} FROM document_use_daily u "
            "WHERE u.kb_id=? AND u.source_id=? AND u.day>=? GROUP BY u.relative_path",
            (kb_id, source, since),
        )
    }
    readable = scope.under(
        context,
        source,
        "",
        principal=query.principal,
        principal_groups=query.principal_groups,
    )
    rows = [
        {"name": str(row["relative_path"]), **_nothing(), **held.get(str(row["relative_path"]), {})}
        for row in readable
    ]
    ordered = _order(rows, query.sort)
    limit, offset = max(1, min(int(query.limit), 200)), max(0, int(query.offset))
    return {
        "source_name": source,
        "total": {
            **{name: sum(row[name] for row in rows) for name in ("found", "cited", "opened")},
            "documents": len(rows),
            "documents_used": sum(1 for row in rows if row["found"] or row["cited"]),
        },
        "documents": ordered[offset : offset + limit],
        "next_offset": offset + limit if offset + limit < len(ordered) else None,
        "trend": _trend(
            context, "u.kb_id=? AND u.source_id=? AND u.day>=?", (kb_id, source, since)
        ),
    }


def _document(context: ServiceContext, kb_id: str, query: UseQuery, since: str) -> dict[str, Any]:
    from pheasant.services import scope

    source, path = str(query.source_name), str(query.path)
    readable = scope.under(
        context,
        source,
        path,
        principal=query.principal,
        principal_groups=query.principal_groups,
    )
    if not any(str(row["relative_path"]) == path for row in readable):
        raise DocumentNotFound(path)
    where = "u.kb_id=? AND u.source_id=? AND u.relative_path=?"
    named = (kb_id, source, path)
    ever = context.state.rows(
        f"SELECT {_SUMS}, {_LATEST}, MIN(u.day) AS first FROM document_use_daily u WHERE {where}",
        named,
    )[0]
    recent = context.state.rows(
        f"SELECT {_SUMS}, {_LATEST} FROM document_use_daily u WHERE {where} AND u.day>=?",
        (*named, since),
    )[0]
    who = _person()
    everyone = allowed("security.manage")
    log = [
        {
            "at": row["used_at"],
            "kind": row["kind"],
            "cited": bool(row["cited"]),
            "rank": row["rank"],
            "surface": row["surface"],
            "run_id": row["run_id"],
            "question": row["question"] if everyone or row["person"] == who else None,
            **({"person": row["person"]} if everyone else {}),
        }
        for row in context.state.rows(
            "SELECT used_at, kind, cited, rank, surface, run_id, question, person "
            f"FROM document_uses u WHERE {where} ORDER BY used_at DESC LIMIT ? OFFSET ?",
            (*named, max(1, min(int(query.limit), 200)), max(0, int(query.offset))),
        )
    ]
    return {
        "source_name": source,
        "path": path,
        "total": _counts(recent),
        "ever": {**_counts(ever), "first_used_on": ever["first"]},
        "trend": _trend(context, f"{where} AND u.day>=?", (*named, since)),
        "log": log,
        "log_kept_days": store.LOG_DAYS,
    }
