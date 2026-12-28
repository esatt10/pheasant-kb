from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from pheasant.artifacts import gaps as domain
from pheasant.persistence import archive as archive_rows
from pheasant.persistence import document_uses, feedback_undo, gap_store, reliance
from pheasant.security.authorization import allowed, require_permission
from pheasant.security.identity import effective_principal
from pheasant.services import ServiceContext, kb_scope
from pheasant.services.errors import InvalidRequest, NotPermitted, ServiceError

logger = logging.getLogger(__name__)
UNDONE = "The mark was undone"


class UnknownMark(ServiceError):
    status = 404
    code = "UNKNOWN_MARK"

    def __init__(self, named: str) -> None:
        super().__init__(f"No answer marked unanswered goes by {named}")


@dataclass(frozen=True)
class MarkQuery:
    undone: bool | None = None
    limit: int = 50
    knowledge_base: str | None = None


def _person() -> str | None:
    return effective_principal(None) or None


def _paths(context: ServiceContext, pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from pheasant.services.source_urls import _source
    from pheasant.sync.web_connector import seed_paths

    named: dict[str, dict[str, str]] = {}
    for page in pages:
        source = str(page["source_id"])
        if source not in named:
            try:
                named[source] = seed_paths(_source(context, source))
            except Exception:
                logger.debug("no page list for %s", source, exc_info=True)
                named[source] = {}
        page["now"] = named[source].get(str(page["url"])) or page["relative_path"]
    return pages


def _needed_elsewhere(state: Any, page: dict[str, Any], answer_id: str | None) -> bool:
    cited = state.rows(
        "SELECT 1 AS x FROM document_uses WHERE source_id=? AND relative_path IN (?,?) "
        "AND cited=1 AND run_id IS DISTINCT FROM ? LIMIT 1",
        (page["source_id"], page["relative_path"], page["now"], answer_id),
    )
    if cited:
        return True
    ids = [
        str(row["id"])
        for row in state.rows(
            "SELECT id FROM artifacts WHERE source_id=? AND relative_path IN (?,?)",
            (page["source_id"], page["relative_path"], page["now"]),
        )
    ]
    return bool(reliance.of_documents(state, ids))


def leave_out(
    context: ServiceContext, kb_id: str, feedback_id: str, answer_id: str | None, question: str
) -> dict[str, Any]:
    state = context.state
    pages = _paths(context, feedback_undo.pages_of(state, kb_id, answer_id, question, _person()))
    if not pages:
        return {"left_out": [], "still_used": []}
    from pheasant.services import archive

    document_uses.WRITER.flush()
    used = [page for page in pages if _needed_elsewhere(state, page, page["answer_id"])]
    leaving = [page for page in pages if page not in used]
    for page in leaving:
        archive_rows.add(
            state,
            source_id=page["source_id"],
            relative_path=page["now"],
            artifact_id=None,
            kind="archived",
            now=archive._now(),
            archived_by=_person(),
        )
    feedback_undo.set_state(state, leaving, feedback_undo.LEFT_OUT, feedback_id)
    for source in sorted({str(page["source_id"]) for page in leaving}):
        archive._apply_removal(context, source)
    return {
        "left_out": [page["url"] for page in leaving],
        "still_used": [page["url"] for page in used],
    }


def bring_back(context: ServiceContext, feedback_id: str) -> list[str]:
    from pheasant.services import archive

    pages = _paths(context, feedback_undo.pages_left_out(context.state, feedback_id))
    by_source: dict[str, list[str]] = {}
    for page in pages:
        by_source.setdefault(str(page["source_id"]), []).extend(
            sorted({str(page["relative_path"]), str(page["now"])})
        )
    for source, paths in by_source.items():
        archive_rows.remove(context.state, source, paths)
    feedback_undo.set_state(context.state, pages, feedback_undo.KEPT, None)
    for source in sorted(by_source):
        archive._indexing(context).start_sync(source)
    return [str(page["url"]) for page in pages]


def marks(context: ServiceContext, query: MarkQuery) -> dict[str, Any]:
    require_permission("knowledge.use")
    kb_id = context.knowledge_base(query.knowledge_base)
    where, params = "", []
    everyone = allowed("artifacts.manage")
    if not everyone:
        where += " AND f.principal IS NOT DISTINCT FROM ?"
        params.append(_person())
    if query.undone is not None:
        where += f" AND w.created_at IS {'NOT ' if query.undone else ''}NULL"
    limit = max(1, min(int(query.limit), 200))
    rows = feedback_undo.marks(context.state, kb_id, where, tuple(params), limit)
    return {
        "knowledge_base": kb_id,
        "everyone": everyone,
        "marks": [_view(context, row) for row in rows],
    }


def _view(context: ServiceContext, row: dict[str, Any]) -> dict[str, Any]:
    left = feedback_undo.pages_left_out(context.state, row["id"])
    named = allowed("security.manage") or row["principal"] == _person()
    return {
        "id": row["id"],
        "answer_id": row["interaction_id"],
        "question": row["question"],
        "reason": row["reason"],
        "marked_at": row["created_at"],
        "marked_by": row["principal"] if named else None,
        "gap_id": row["gap_id"],
        "undone_at": row["undone_at"],
        "undone_by": row["undone_by"] if named else None,
        "pages_left_out": [str(page["url"]) for page in left],
    }


def undo(
    context: ServiceContext,
    feedback_id: str | None = None,
    answer_id: str | None = None,
    knowledge_base: str | None = None,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    kb_id = context.knowledge_base(knowledge_base)
    named = (feedback_id or answer_id or "").strip()
    if not named:
        raise InvalidRequest("name the mark (feedback_id) or its answer (interaction_id)")
    where = " AND f.id=?" if feedback_id else " AND ? IN (f.interaction_id, f.id)"
    found = feedback_undo.marks(context.state, kb_id, where, (named,), 20)
    if not found:
        raise UnknownMark(named)
    who = _person()
    if not allowed("artifacts.manage"):
        found = [row for row in found if row["principal"] == who]
        if not found:
            raise NotPermitted("Only the person who marked it, or a Contributor, can undo this.")
    undone, pages = 0, []
    with kb_scope.bound(kb_id):
        for row in found:
            if row["undone_at"]:
                continue
            if feedback_undo.withdraw(context.state, kb_id, str(row["id"]), who):
                undone += 1
                _leave_gap(context.state, kb_id, row, who)
            pages += bring_back(context, str(row["id"]))
    fresh = feedback_undo.marks(context.state, kb_id, " AND f.id=?", (found[0]["id"],), 1)
    return {
        "knowledge_base": kb_id,
        "undone": undone,
        "already_undone": undone == 0,
        "mark": _view(context, fresh[0]),
        "pages_brought_back": pages,
    }


def _leave_gap(state: Any, kb_id: str, row: dict[str, Any], who: str | None) -> None:
    gap_id = row["gap_id"]
    if not gap_id:
        return
    gap_store.drop_ask(state, gap_id, f"fb:{row['id']}")
    gap = gap_store.get(state, kb_id, gap_id)
    now = domain.iso(domain.utc_now())
    left = gap_store.asks(state, gap_id, limit=1)
    if gap is not None and not left and gap["status"] in domain.WORKING:
        gap_store.update(state, kb_id, gap_id, status="rejected", rejected_demand=0, updated_at=now)
    detail = {"reason": UNDONE, "asks_left": bool(left)}
    domain.record(state, kb_id, gap_id, "mark_undone", actor=who, detail=detail, at=now)
