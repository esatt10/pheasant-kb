from __future__ import annotations

from typing import Any

from pheasant.persistence import change_events
from pheasant.security.authorization import allowed, require_permission
from pheasant.security.identity import effective_principal
from pheasant.services import ServiceContext, findings, kb_scope
from pheasant.services.errors import InvalidRequest

DOCUMENTS = (change_events.ADDED, change_events.CHANGED, change_events.REMOVED)
FINDINGS = tuple(f"finding.{state}" for state in findings.STATES)
PERSONAL = (change_events.NOTICE, change_events.DUE, change_events.PREPARED)
KINDS = {
    "documents": DOCUMENTS,
    "findings": FINDINGS,
    "watches": (change_events.WATCH, change_events.NOTICE),
    "drafts": (change_events.DRAFT,),
    "gaps": (change_events.GAP,),
    "conflicts": (change_events.CONFLICT,),
    "schedules": (change_events.DUE,),
    "prepared": (change_events.PREPARED,),
}
LIMIT, MAX_LIMIT, SCAN = 50, 200, 500


def _cursor(value: Any) -> tuple[int, int] | None:
    if value in (None, ""):
        return None
    try:
        txid, seq = str(value).split(".")
        return int(txid), int(seq)
    except ValueError:
        raise InvalidRequest("cursor must be the next value of an earlier call") from None


def _wanted(kinds: Any) -> tuple[str, ...]:
    asked = [kinds] if isinstance(kinds, str) else list(kinds or KINDS)
    unknown = [kind for kind in asked if kind not in KINDS]
    if unknown:
        raise InvalidRequest(f"kinds are {', '.join(KINDS)}")
    return tuple(name for kind in asked for name in KINDS[kind])


def list_changes(
    context: ServiceContext,
    *,
    cursor: str | None = None,
    kinds: Any = None,
    knowledge_base: str | None = None,
    limit: int = LIMIT,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
) -> dict[str, Any]:
    require_permission("knowledge.use")
    after, wanted = _cursor(cursor), _wanted(kinds)
    size = max(1, min(int(limit), MAX_LIMIT))
    with kb_scope.bound(context.knowledge_base(knowledge_base)):
        kb_id = context.knowledge_base()
        events = change_events.settled(context.state, after, SCAN, kinds=wanted)
        shown = _seen(context, kb_id, events, principal, principal_groups)
        changes: list[dict[str, Any]] = []
        last = after
        for event in events:
            if len(changes) >= size:
                break
            last = (int(event["txid"]), int(event["seq"]))
            if event["id"] in shown:
                changes.append(shown[event["id"]])
    behind = bool(events) and last != (int(events[-1]["txid"]), int(events[-1]["seq"]))
    return {
        "knowledge_base": kb_id,
        "changes": changes,
        "next": f"{last[0]}.{last[1]}" if last else None,
        "more": behind or len(events) == SCAN,
    }


def _seen(
    context: ServiceContext,
    kb_id: str,
    events: list[dict[str, Any]],
    principal: str | None,
    groups: list[str] | None,
) -> dict[str, dict[str, Any]]:
    from pheasant.services.inventory_detail import _rows_for

    configured = context.config.knowledge_base_id
    own = [
        event
        for event in events
        if (
            event["kb_id"] == kb_id
            if event["kind"] not in DOCUMENTS
            else kb_scope.owner_of(str(event["source_id"] or ""), configured) == kb_id
        )
    ]
    pages = _rows_for(
        context,
        sorted(
            {str(e["item_id"]) for e in own if e["kind"] in DOCUMENTS}
            | {str(d) for e in own for d in e["payload"].get("documents") or ()}
        ),
        principal,
        groups,
    )
    notes = _notes(context, kb_id, own, principal)
    saved = _saved(context, own, principal)
    who = effective_principal(principal) or ""
    out = {}
    for event in own:
        base = {
            "kind": event["kind"],
            "at": event["recorded_at"],
            "by_agent": (event["cause"] or {}).get("agent") or None,
        }
        if event["kind"] in FINDINGS:
            note = notes.get(str(event["item_id"]))
            if note:
                out[event["id"]] = {**base, "finding": note["id"], "text": note["text"][:300]}
        elif event["kind"] in (change_events.WATCH, change_events.DRAFT):
            title = saved.get(str(event["item_id"]))
            if title is not None:
                out[event["id"]] = {**base, "id": event["item_id"], "title": title}
        elif event["kind"] in PERSONAL:
            if event["payload"].get("person") == who:
                out[event["id"]] = {**base, "id": event["item_id"]}
        elif event["kind"] == change_events.GAP:
            out[event["id"]] = {
                **base,
                "id": event["item_id"],
                "action": event["payload"].get("action"),
                "for_you": event["payload"].get("owner") == who,
            }
        elif event["kind"] == change_events.CONFLICT:
            sides = [str(d) for d in event["payload"].get("documents") or ()]
            if sides and all(side in pages for side in sides):
                out[event["id"]] = {
                    **base,
                    "id": event["item_id"],
                    "documents": [
                        {"source": pages[s]["source_id"], "path": pages[s]["relative_path"]}
                        for s in sides
                    ],
                }
        elif str(event["item_id"]) in pages:
            row = pages[str(event["item_id"])]
            out[event["id"]] = {
                **base,
                "document": event["item_id"],
                "source": row["source_id"],
                "path": row["relative_path"],
            }
        elif event["kind"] == change_events.REMOVED and not context.config.security.acl_enforced:
            out[event["id"]] = {
                **base,
                "document": event["item_id"],
                "source": event["source_id"],
            }
    return out


def _saved(
    context: ServiceContext, events: list[dict[str, Any]], principal: str | None
) -> dict[str, str]:
    kinds = (change_events.WATCH, change_events.DRAFT)
    ids = sorted({str(e["item_id"]) for e in events if e["kind"] in kinds})
    if not ids:
        return {}
    rows = context.state.rows(
        "SELECT id, title FROM saved_artifacts WHERE id = ANY(?::text[]) AND kb_id=? "
        "AND archived_at IS NULL AND (COALESCE(payload_json::jsonb->>'scope','org')='org' "
        "OR owner=?)",
        (ids, context.knowledge_base(), effective_principal(principal) or None),
    )
    return {str(row["id"]): str(row["title"] or "") for row in rows}


def _notes(
    context: ServiceContext, kb_id: str, events: list[dict[str, Any]], principal: str | None
) -> dict[str, dict[str, Any]]:
    ids = sorted({str(e["item_id"]) for e in events if e["kind"] in FINDINGS})
    if not ids:
        return {}
    rows = [
        dict(row)
        for row in context.state.rows(
            "SELECT * FROM memory_candidates WHERE id = ANY(?::text[]) AND rule_id=? AND kb_id=?",
            (ids, findings.RULE, kb_id),
        )
    ]
    seen = findings.visible(context, rows, principal, reviewing=allowed("artifacts.manage"))
    return {str(row["id"]): findings.shape(row) for row in seen}
