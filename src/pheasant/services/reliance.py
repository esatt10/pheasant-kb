from __future__ import annotations

from typing import Any

from pheasant.persistence import reliance as rows_of
from pheasant.registry.kb_names import local_name
from pheasant.security.authorization import allowed, require_permission
from pheasant.security.identity import effective_principal
from pheasant.services import ServiceContext, findings
from pheasant.services.errors import DocumentNotFound

LIMIT = 100
LABELS = {
    rows_of.DRAFT: "Draft",
    rows_of.WATCH: "Watched question",
    rows_of.ANSWER: "Saved answer",
    rows_of.FINDING: "Finding",
    rows_of.BRIEF: "Agent brief",
}
OPENS = {
    rows_of.DRAFT: "/artifacts?artifact={id}",
    rows_of.WATCH: "/watches?watch={id}",
    rows_of.ANSWER: "/artifacts?artifact={id}",
    rows_of.FINDING: "/artifacts?view=findings",
}


def who_relies_on(
    context: ServiceContext,
    document: str,
    *,
    source_name: str | None = None,
    knowledge_base: str | None = None,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
    limit: int = LIMIT,
) -> dict[str, Any]:
    from pheasant.services import kb_scope

    require_permission("knowledge.use")
    with kb_scope.bound(context.knowledge_base(knowledge_base)):
        row = _document(context, document, source_name, principal, principal_groups)
        found = rows_of.of_documents(context.state, [str(row["id"])])
        kb_id = context.knowledge_base()
        used = [item for item in found if item["kb_id"] == kb_id]
        shown = readable(context, used, principal)
    size = max(1, min(int(limit), LIMIT))
    return {
        "knowledge_base": kb_id,
        "document": str(row["id"]),
        "source": local_name(str(row["source_id"])),
        "path": row["relative_path"],
        "used_by": [shape(item, principal) for item in shown[:size]],
        "count": len(shown),
        "hidden": len(used) - len(shown),
    }


def _document(
    context: ServiceContext,
    document: str,
    source_name: str | None,
    principal: str | None,
    groups: list[str] | None,
) -> dict[str, Any]:
    from pheasant.services.inventory_detail import _find, _rows_for

    wanted = str(document or "").strip()
    held = _rows_for(context, [wanted], principal, groups).get(wanted) if wanted else None
    if held is None:
        matches = _find(context, wanted, source_name, principal, groups) if wanted else []
        if not matches:
            raise DocumentNotFound(wanted)
        held = matches[0]
    return dict(held)


def readable(
    context: ServiceContext, used: list[dict[str, Any]], principal: str | None
) -> list[dict[str, Any]]:
    who = effective_principal(principal) or None
    saved = _open_saved(context, used, who)
    notes = _open_findings(context, used, principal)
    return [
        item
        for item in used
        if (
            item["user_id"] in saved
            if item["kind"] in (rows_of.DRAFT, rows_of.WATCH, rows_of.ANSWER)
            else item["user_id"] in notes
            if item["kind"] == rows_of.FINDING
            else item["principal"] == who
        )
    ]


def _open_saved(context: ServiceContext, used: list[dict[str, Any]], who: str | None) -> set[str]:
    ids = sorted({item["user_id"] for item in used if item["kind"] not in ("finding", "brief")})
    if not ids:
        return set()
    rows = context.state.rows(
        "SELECT id FROM saved_artifacts WHERE id = ANY(?::text[]) AND kb_id=? "
        "AND archived_at IS NULL AND (COALESCE(payload_json::jsonb->>'scope','org')='org' "
        "OR owner=?)",
        (ids, context.knowledge_base(), who),
    )
    return {str(row["id"]) for row in rows}


def _open_findings(
    context: ServiceContext, used: list[dict[str, Any]], principal: str | None
) -> set[str]:
    ids = sorted({item["user_id"] for item in used if item["kind"] == rows_of.FINDING})
    if not ids:
        return set()
    rows = [
        dict(row)
        for row in context.state.rows(
            "SELECT * FROM memory_candidates WHERE id = ANY(?::text[]) AND rule_id=? "
            "AND status IN ('pending','admitted','needs_look')",
            (ids, findings.RULE),
        )
    ]
    seen = findings.visible(context, rows, principal, reviewing=allowed("artifacts.manage"))
    return {str(row["id"]) for row in seen}


def shape(item: dict[str, Any], principal: str | None) -> dict[str, Any]:
    kind = str(item["kind"])
    opens = OPENS.get(kind)
    return {
        "kind": kind,
        "label": LABELS.get(kind, kind),
        "id": item["user_id"],
        "title": item["title"],
        "person": item["principal"],
        "yours": item["principal"] == (effective_principal(principal) or None),
        "changed_since": bool(item["current_sha"] != item["seen_sha"]),
        "link": opens.format(id=item["user_id"]) if opens else None,
        "at": item["updated_at"],
    }
